//! Resident TinyASR for grounder-voice: loads one model once and serves sessions over stdin/stdout.
//!
//!   tinyasr-helper <model.tzf> <silero_vad.onnx> [--lang en] [--beam 4] [--threads 4] [--lead-ms 0]
//!                  [--fallback-phrases P1<U+001F>P2...] [--extra-pack other.tzf]
//!
//! Every session is a `tinyasr::Session` over the same loaded `Models` (shared weights), named by the caller
//! (grounder-voice: `main` for the turn, `kw` for the interrupt listener, `sN` for open_stream). Each session runs on
//! its own worker thread, so the listener never delays the turn's final text; `close` ends that thread.
//! `--lead-ms`: silence pushed before each session's first audio (default 0; the backend passes 0 too: 800 ms heard
//! more short commands but cost 1.4 points on the study's held-out clips).
//! `--fallback-phrases`: extra context phrases for the empty-short-turn span decode only (the backend passes its short
//! commands), so they never bias a normal turn.
//!
//! Input, one command per line, fields separated by TAB:
//!   start  SID  SCORE  [KW]  PHRASES        new session SID (replaces an old one); PHRASES joined by U+001F; KW = 1
//!                                            makes it a keyword session (hits are reported as "interrupt" events)
//!   audio  SID|*  NBYTES                     then NBYTES of 16 kHz mono s16le; `*` feeds every open session
//!   finish SID  PAD_MS                       append PAD_MS of silence, finish, report "final"; the session closes
//!                                            (its worker thread stays for the next `start SID` until `close SID`)
//!   close  SID                               drop the session (no final) and end its worker thread; answers "closed"
//!   sync   SID                               answer "synced" once everything sent to SID before it is processed
//!   rss                                      report peak RSS
//!   quit
//! Output, one JSON object per line:
//!   {"ev":"ready","load_s":..,"peak_rss":..,"langs":[..]}
//!   {"ev":"partial","sid":..,"text":..,"audio_s":..}         committed + not-yet-final words, when the text changes
//!   {"ev":"final","sid":..,"text":..,"audio_s":..,"finish_s":..,"nbest":[..]}   finish_s: wall time of finish()
//!       alone; nbest: the turn's beam-search n-best lists (confidence.patch on the pinned crate), oldest search first;
//!       "fallback":true when the session's text was empty and the turn (<= 4 s, with sound) was decoded again as
//!       one span with no VAD (Models::decode_span); then text and nbest are that decode's (text may still be ""
//!       with a non-empty nbest: the caller can take a short command from lower in the beam)
//!   {"ev":"interrupt","sid":..,"word":..,"text":..,"stage":S,"audio_s":..}   once per keyword and stage S:
//!       "partial" (anywhere in the live text), "repeat" (two updates in a row), "open" (committed or full-context
//!       re-decoded text, which the keyword bias acts on), "final" (after finish)
//!   {"ev":"rss","peak_rss":..}   {"ev":"error","sid":..,"msg":..}   {"ev":"closed","sid":..}
//! Nothing is logged to disk and no audio is kept after a session closes.
use std::collections::HashMap;
use std::io::{BufRead, BufReader, Read, Write};
use std::sync::mpsc::{channel, Sender};
use std::sync::{Arc, Mutex};
use std::time::Instant;

fn esc(s: &str) -> String {
    let mut o = String::with_capacity(s.len() + 2);
    for c in s.chars() {
        match c {
            '"' => o.push_str("\\\""),
            '\\' => o.push_str("\\\\"),
            '\n' => o.push_str("\\n"),
            '\r' => o.push_str("\\r"),
            '\t' => o.push_str("\\t"),
            c if (c as u32) < 0x20 => o.push_str(&format!("\\u{:04x}", c as u32)),
            c => o.push(c),
        }
    }
    o
}

#[cfg(unix)]
fn peak_rss() -> i64 {
    #[repr(C)]
    struct Rusage { utime: [i64; 2], stime: [i64; 2], maxrss: i64, rest: [i64; 13] }
    unsafe extern "C" { fn getrusage(who: i32, r: *mut Rusage) -> i32; }
    let mut u: Rusage = unsafe { std::mem::zeroed() };
    unsafe { getrusage(0, &mut u) };
    // bytes on macOS, KiB on Linux
    if cfg!(target_os = "macos") { u.maxrss } else { u.maxrss * 1024 }
}
#[cfg(not(unix))]
fn peak_rss() -> i64 { 0 }

type Out = Arc<Mutex<std::io::Stdout>>;
fn emit(out: &Out, line: String) {
    let mut o = out.lock().unwrap();
    let _ = o.write_all(line.as_bytes());
    let _ = o.write_all(b"\n");
    let _ = o.flush();
}

fn text_of(words: &[tinyasr::Word]) -> String {
    let mut t = String::new();
    for w in words {
        if !t.is_empty() && !w.join { t.push(' '); }
        t.push_str(&w.text);
    }
    t
}

/// The session's beam-search n-best lists (confidence.patch on the pinned crate), oldest search first, each best
/// first: [[[["word", ...], logp], ...], ...].
fn nbest_json(lists: &[Vec<(Vec<String>, f32)>]) -> String {
    let list = |l: &Vec<(Vec<String>, f32)>| {
        let hyps: Vec<String> = l.iter().map(|(ws, lp)| {
            let ws: Vec<String> = ws.iter().map(|w| format!("\"{}\"", esc(w))).collect();
            format!("[[{}],{:.3}]", ws.join(","), if lp.is_finite() { *lp } else { -1e9 })
        }).collect();
        format!("[{}]", hyps.join(","))
    };
    format!("[{}]", lists.iter().map(list).collect::<Vec<_>>().join(","))
}

/// Lower-case letter/apostrophe tokens: what keyword matching compares.
fn tokens(s: &str) -> Vec<String> {
    s.to_lowercase().replace('’', "'")
        .split(|c: char| !(c.is_alphanumeric() || c == '\''))
        .filter(|w| !w.is_empty()).map(String::from).collect()
}

enum Cmd {
    Start { score: f32, kw: bool, phrases: Vec<String> },
    Audio(Arc<Vec<f32>>),
    Finish { pad: usize },
    Close,
    Sync,
}

struct Live<'m> {
    s: tinyasr::Session<'m>,
    kw: Option<Vec<Vec<String>>>, // keyword phrases as tokens
    hit: Vec<u8>,                 // per keyword: stages already reported (bit per stage)
    streak: Vec<u32>,             // per keyword: consecutive updates whose text has it
    committed: Vec<tinyasr::Word>,
    open: Vec<tinyasr::Word>,     // not final yet: the full-context re-decode (context-biased beam)
    tail: Vec<tinyasr::Word>,     // not final yet: the greedy streaming pass after it (newest, least sure)
    shown: String,
    n: usize, // samples fed
    score: f32,
    phrases: Vec<String>, // the session's context phrases (the short-turn fallback decodes with them too)
    raw: Vec<f32>,        // the turn's audio, first FALLBACK_KEEP samples: a short turn the VAD missed is decoded whole
}

/// A turn whose final text is empty, with sound in it and at most this long (samples), is decoded once more as a
/// whole span with no VAD (Models::decode_span): the VAD misses many one-word turns ("Okay.", "Mm-hmm").
const FALLBACK_MAX: usize = 4 * 16000;
const FALLBACK_KEEP: usize = 10 * 16000;
/// RMS below which a turn is silence, not a command the VAD missed.
const FALLBACK_RMS: f32 = 0.004;

fn has(toks: &[String], k: &[String]) -> bool {
    !k.is_empty() && toks.len() >= k.len() && toks.windows(k.len()).any(|w| w == k)
}

impl<'m> Live<'m> {
    fn apply(&mut self, sid: &str, out: &Out, ev: Vec<tinyasr::Event>, stage: &str) {
        let mut changed = false;
        for e in ev {
            match e {
                tinyasr::Event::Commit(w) => { self.committed.extend(w); self.open.clear(); self.tail.clear(); changed = true; }
                tinyasr::Event::Replace(w) => { self.committed = w; self.open.clear(); self.tail.clear(); changed = true; }
                tinyasr::Event::Partial { open, tail } => { self.open = open; self.tail = tail; changed = true; }
                _ => {}
            }
        }
        let fin = stage == "final";
        if !changed && !fin { return; }
        let mut sure = self.committed.clone();
        sure.extend(self.open.iter().cloned());
        let mut all = sure.clone();
        all.extend(self.tail.iter().cloned());
        let text = text_of(&all);
        let audio_s = self.n as f64 / 16000.0;
        if !fin && text != self.shown {
            emit(out, format!("{{\"ev\":\"partial\",\"sid\":\"{}\",\"text\":\"{}\",\"audio_s\":{:.3}}}", esc(sid), esc(&text), audio_s));
            self.shown = text.clone();
        }
        let Some(kws) = &self.kw else { return };
        // stages, each reported once per keyword: "partial" (anywhere in the live text, the greedy tail included),
        // "repeat" (in two updates in a row), "open" (in the committed or full-context text), "final" (after finish)
        let (t_all, t_sure) = (tokens(&text), tokens(&text_of(&sure)));
        for (i, k) in kws.iter().enumerate() {
            let in_all = has(&t_all, k);
            self.streak[i] = if in_all { self.streak[i] + 1 } else { 0 };
            let mut stages: Vec<(u8, &str)> = Vec::new();
            if in_all { stages.push((1, "partial")); }
            if self.streak[i] >= 2 { stages.push((2, "repeat")); }
            if has(&t_sure, k) { stages.push((4, "open")); }
            if fin && in_all { stages.push((8, "final")); }
            for (bit, st) in stages {
                if self.hit[i] & bit != 0 { continue; }
                self.hit[i] |= bit;
                emit(out, format!("{{\"ev\":\"interrupt\",\"sid\":\"{}\",\"word\":\"{}\",\"text\":\"{}\",\"stage\":\"{}\",\"audio_s\":{:.3}}}",
                                  esc(sid), esc(&k.join(" ")), esc(&text), st, audio_s));
            }
        }
    }
}

fn worker(m: &tinyasr::Models, lang: &str, beam: usize, lead: usize, fbp: &[String], sid: String, rx: std::sync::mpsc::Receiver<Cmd>, out: Out) {
    let mut live: Option<Live> = None;
    for cmd in rx {
        match cmd {
            Cmd::Start { score, kw, phrases } => {
                let _ = m.take_nbest();  // this thread's searches from an earlier session
                match tinyasr::Session::new(m, lang, tinyasr::Options { beam, ..Default::default() }) {
                    Ok(mut s) => {
                        let p: Vec<&str> = phrases.iter().map(|x| x.as_str()).filter(|x| !x.trim().is_empty()).collect();
                        if !p.is_empty() { s.set_context_phrases(&p, score); }
                        let kws = kw.then(|| phrases.iter().map(|x| tokens(x)).collect::<Vec<_>>());
                        let nk = kws.as_ref().map_or(0, |k| k.len());
                        // silence before the first audio: a turn opened at speech onset starts with a word, and the
                        // session's VAD marks speech late, so its start was lost ("Stop." came back empty)
                        if lead > 0 { let _ = s.push(&vec![0.0f32; lead]); }
                        live = Some(Live { s, kw: kws, hit: vec![0; nk], streak: vec![0; nk], committed: Vec::new(), open: Vec::new(),
                                           tail: Vec::new(), shown: String::new(), n: 0, score, phrases: phrases.clone(), raw: Vec::new() });
                    }
                    Err(e) => emit(&out, format!("{{\"ev\":\"error\",\"sid\":\"{}\",\"msg\":\"{}\"}}", esc(&sid), esc(&e))),
                }
            }
            Cmd::Audio(pcm) => {
                if let Some(l) = live.as_mut() {
                    l.n += pcm.len();
                    if l.kw.is_none() && l.raw.len() < FALLBACK_KEEP {
                        let k = (FALLBACK_KEEP - l.raw.len()).min(pcm.len());
                        l.raw.extend_from_slice(&pcm[..k]);
                    }
                    let ev = l.s.push(&pcm);
                    l.apply(&sid, &out, ev, "push");
                }
            }
            Cmd::Finish { pad } => {
                if let Some(mut l) = live.take() {
                    if pad > 0 { l.n += pad; let ev = l.s.push(&vec![0.0f32; pad]); l.apply(&sid, &out, ev, "push"); }
                    let t = Instant::now();
                    let ev = l.s.finish();
                    let fin = t.elapsed().as_secs_f64();
                    l.apply(&sid, &out, ev, "final");
                    let mut text = text_of(&l.committed);
                    let mut nb = m.take_nbest();
                    let mut fallback = false;
                    let rms = if l.raw.is_empty() { 0.0 } else { (l.raw.iter().map(|x| x * x).sum::<f32>() / l.raw.len() as f32).sqrt() };
                    if text.trim().is_empty() && l.kw.is_none() && l.n <= FALLBACK_MAX && rms >= FALLBACK_RMS {
                        let mut span = vec![0.0f32; 8000];
                        span.extend_from_slice(&l.raw);
                        span.extend(std::iter::repeat(0.0f32).take(8000));
                        // the session's phrases plus --fallback-phrases (the short commands: only short, empty turns
                        // get them, so a long turn's "Move" never becomes "Mute")
                        let mut p: Vec<&str> = fbp.iter().map(|x| x.as_str()).filter(|x| !x.trim().is_empty()).collect();
                        p.extend(l.phrases.iter().map(|x| x.as_str()).filter(|x| !x.trim().is_empty()));
                        if let Ok(got) = m.decode_span(&span, lang, beam, &p, l.score) {
                            // an empty top can still have the word lower in the beam: the n-best goes out either way
                            let fb = m.take_nbest();
                            if !got.trim().is_empty() { text = got; fallback = true; nb = fb; }
                            else if fb.iter().flatten().any(|(w, _)| !w.is_empty()) { fallback = true; nb = fb; }
                        }
                    }
                    let fin = if fallback { t.elapsed().as_secs_f64() } else { fin };
                    emit(&out, format!("{{\"ev\":\"final\",\"sid\":\"{}\",\"text\":\"{}\",\"audio_s\":{:.3},\"finish_s\":{:.4},\"fallback\":{},\"nbest\":{}}}",
                                       esc(&sid), esc(&text), l.n as f64 / 16000.0, fin, fallback, nbest_json(&nb)));
                } else {
                    emit(&out, format!("{{\"ev\":\"final\",\"sid\":\"{}\",\"text\":\"\",\"audio_s\":0,\"finish_s\":0,\"no_session\":true}}", esc(&sid)));
                }
            }
            Cmd::Sync => emit(&out, format!("{{\"ev\":\"synced\",\"sid\":\"{}\"}}", esc(&sid))),
            Cmd::Close => {
                live = None;
                emit(&out, format!("{{\"ev\":\"closed\",\"sid\":\"{}\"}}", esc(&sid)));
            }
        }
    }
}

fn main() {
    let a: Vec<String> = std::env::args().collect();
    if a.len() < 3 {
        eprintln!("usage: tinyasr-helper <model.tzf> <vad.onnx> [--lang en] [--beam 4] [--threads 4] [--extra-pack P]");
        std::process::exit(2);
    }
    let opt = |k: &str| a.iter().position(|x| x == k).and_then(|i| a.get(i + 1)).cloned();
    let lang = opt("--lang").unwrap_or_else(|| "en".into());
    let beam: usize = opt("--beam").and_then(|x| x.parse().ok()).unwrap_or(4);
    let lead: usize = opt("--lead-ms").and_then(|x| x.parse::<usize>().ok()).unwrap_or(0) * 16;
    let fbp: Vec<String> = opt("--fallback-phrases").map(|x| x.split('\u{1f}').map(|s| s.to_string()).collect()).unwrap_or_default();
    let fbp = &fbp;
    let threads: usize = opt("--threads").and_then(|x| x.parse().ok()).unwrap_or(4);
    let out: Out = Arc::new(Mutex::new(std::io::stdout()));
    let t0 = Instant::now();
    let mut m = match tinyasr::Models::load_file(&a[1], &a[2]) {
        Ok(m) => m,
        Err(e) => { emit(&out, format!("{{\"ev\":\"error\",\"sid\":\"\",\"msg\":\"load: {}\"}}", esc(e))); std::process::exit(1); }
    };
    m.set_threads(threads);
    // first-run setup counts as load (as in the study runner)
    { let mut s = tinyasr::Session::new(&m, &lang, tinyasr::Options { beam, ..Default::default() }).unwrap_or_else(|e| { eprintln!("{e}"); std::process::exit(1) });
      s.push(&vec![0.0f32; 8000]); s.finish(); }
    // measurement only: a second pack loaded and warmed in the same process (never used for recognition)
    let extra = opt("--extra-pack").map(|p| {
        let mut x = tinyasr::Models::load_file(&p, &a[2]).expect("extra pack");
        x.set_threads(threads);
        { let mut s = tinyasr::Session::new(&x, &lang, Default::default()).unwrap(); s.push(&vec![0.0f32; 16000]); s.finish(); }
        x
    });
    let langs: Vec<String> = m.langs().iter().map(|l| format!("\"{}\"", esc(l))).collect();
    emit(&out, format!("{{\"ev\":\"ready\",\"load_s\":{:.4},\"peak_rss\":{},\"langs\":[{}],\"beam\":{},\"threads\":{},\"extra_pack\":{}}}",
                       t0.elapsed().as_secs_f64(), peak_rss(), langs.join(","), beam, threads, extra.is_some()));
    let m = &m;
    std::thread::scope(|scope| {
        let mut workers: HashMap<String, Sender<Cmd>> = HashMap::new();
        let get = |sid: &str, workers: &mut HashMap<String, Sender<Cmd>>| -> Sender<Cmd> {
            workers.entry(sid.to_string()).or_insert_with(|| {
                let (tx, rx) = channel();
                let (o, l, s) = (out.clone(), lang.clone(), sid.to_string());
                scope.spawn(move || worker(m, &l, beam, lead, fbp, s, rx, o));
                tx
            }).clone()
        };
        let mut r = BufReader::new(std::io::stdin().lock());
        let mut line = String::new();
        loop {
            line.clear();
            if r.read_line(&mut line).unwrap_or(0) == 0 { break; }
            let l = line.trim_end_matches(['\n', '\r']);
            let f: Vec<&str> = l.split('\t').collect();
            match f[0] {
                "start" if f.len() >= 3 => {
                    let score: f32 = f[2].parse().unwrap_or(tinyasr::DEFAULT_CONTEXT_SCORE);
                    let (kw, rest) = if f.len() >= 5 { (f[3] == "1", f[4]) } else { (false, f.get(3).copied().unwrap_or("")) };
                    let phrases = rest.split('\u{1f}').filter(|x| !x.is_empty()).map(String::from).collect();
                    let _ = get(f[1], &mut workers).send(Cmd::Start { score, kw, phrases });
                }
                "audio" if f.len() >= 3 => {
                    let n: usize = f[2].parse().unwrap_or(0);
                    let mut buf = vec![0u8; n];
                    if r.read_exact(&mut buf).is_err() { break; }
                    let pcm: Arc<Vec<f32>> = Arc::new(buf.chunks_exact(2).map(|c| i16::from_le_bytes([c[0], c[1]]) as f32 / 32768.0).collect());
                    if f[1] == "*" {
                        for tx in workers.values() { let _ = tx.send(Cmd::Audio(pcm.clone())); }
                    } else {
                        let _ = get(f[1], &mut workers).send(Cmd::Audio(pcm));
                    }
                }
                "finish" if f.len() >= 2 => {
                    let pad_ms: usize = f.get(2).and_then(|x| x.parse().ok()).unwrap_or(0);
                    let _ = get(f[1], &mut workers).send(Cmd::Finish { pad: pad_ms * 16 });
                }
                "sync" if f.len() >= 2 => { let _ = get(f[1], &mut workers).send(Cmd::Sync); }
                // close drops the session and ends its worker thread (the ID can be used again: a new worker starts)
                "close" if f.len() >= 2 => match workers.remove(f[1]) {
                    Some(tx) => { let _ = tx.send(Cmd::Close); }
                    None => emit(&out, format!("{{\"ev\":\"closed\",\"sid\":\"{}\"}}", esc(f[1]))),
                },
                "rss" => emit(&out, format!("{{\"ev\":\"rss\",\"peak_rss\":{}}}", peak_rss())),
                "quit" => break,
                "" => {}
                _ => emit(&out, format!("{{\"ev\":\"error\",\"sid\":\"\",\"msg\":\"bad command: {}\"}}", esc(&l.chars().take(80).collect::<String>()))),
            }
        }
        drop(workers); // workers end when their channel closes
    });
    drop(extra);
}

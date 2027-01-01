// usage: tinyasr-run <model.tzf> <vad.onnx> <lang> <beam> <threads> <para|-> <wav>...
// env: CTX=tsv(clip\tphrase|phrase) CTX_SCORE=f PAD_MS=n STREAM=1 (Session, 640 ms pushes; final_s = finish())
use std::time::Instant;
fn read_wav(p: &str) -> Vec<f32> {
    let b = std::fs::read(p).unwrap();
    let mut i = 12;
    while i + 8 <= b.len() {
        let id = &b[i..i + 4];
        let n = u32::from_le_bytes(b[i + 4..i + 8].try_into().unwrap()) as usize;
        if id == b"data" {
            return b[i + 8..(i + 8 + n).min(b.len())].chunks_exact(2)
                .map(|c| i16::from_le_bytes([c[0], c[1]]) as f32 / 32768.0).collect();
        }
        i += 8 + n + (n & 1);
    }
    panic!("no data chunk in {p}");
}
fn esc(s: &str) -> String { s.replace('\\', "\\\\").replace('"', "\\\"") }
fn maxrss() -> i64 {
    unsafe {
        let mut u: libc_rusage = std::mem::zeroed();
        getrusage(0, &mut u);
        u.ru_maxrss
    }
}
#[repr(C)]
struct libc_rusage { ru_utime: [i64; 2], ru_stime: [i64; 2], ru_maxrss: i64, rest: [i64; 13] }
unsafe extern "C" { fn getrusage(who: i32, r: *mut libc_rusage) -> i32; }

fn words_text(words: &[tinyasr::Word]) -> String {
    let mut text = String::new();
    for w in words { if !text.is_empty() && !w.join { text.push(' '); } text.push_str(&w.text); }
    text
}
fn main() {
    let a: Vec<String> = std::env::args().collect();
    let t0 = Instant::now();
    let mut m = tinyasr::Models::load_file(&a[1], &a[2]).unwrap();
    if a[6] != "-" { m.set_para_file(Some(std::path::Path::new(&a[6]))).unwrap(); }
    m.set_threads(a[5].parse().unwrap());
    let beam: usize = a[4].parse().unwrap();
    let ctx: std::collections::HashMap<String,Vec<String>> = match std::env::var("CTX") { Ok(f) => std::fs::read_to_string(f).unwrap().lines().filter_map(|l| l.split_once('\t')).map(|(a,b)| (a.to_string(), b.split('|').filter(|x| !x.is_empty()).map(String::from).collect())).collect(), Err(_) => Default::default() };
    let score: f32 = std::env::var("CTX_SCORE").ok().and_then(|x| x.parse().ok()).unwrap_or(tinyasr::DEFAULT_CONTEXT_SCORE);
    let stream = std::env::var("STREAM").map(|v| v == "1").unwrap_or(false);
    let pad: usize = std::env::var("PAD_MS").ok().and_then(|x| x.parse().ok()).unwrap_or(0) * 16;
    { let mut t = tinyasr::Transcription::new(&m, &a[3], beam).unwrap(); t.push(&vec![0.0f32; 8000]); t.finish(); for _ in t.by_ref() {} }
    let load_s = t0.elapsed().as_secs_f64();
    println!("{{\"_meta\": {{\"load_s\": {:.4}, \"rss_after_load\": {}, \"beam\": {}, \"stream\": {}, \"pad_ms\": {}, \"ctx_score\": {}}}}}", load_s, maxrss(), beam, stream, pad / 16, score);
    for p in &a[7..] {
        let mut pcm = read_wav(p);
        if pad > 0 { let mut v = vec![0.0f32; pad]; v.extend_from_slice(&pcm); v.extend(std::iter::repeat(0.0f32).take(pad)); pcm = v; }
        let name = std::path::Path::new(p).file_name().unwrap().to_string_lossy().to_string();
        let phrases: Vec<&str> = ctx.get(&name).map(|v| v.iter().map(|x| x.as_str()).collect()).unwrap_or_default();
        let _ = m.take_nbest();
        let (text, dt, fin) = if stream {
            let opt = tinyasr::Options { beam, ..Default::default() };
            let t1 = Instant::now();
            let mut s = tinyasr::Session::new(&m, &a[3], opt).unwrap();
            if !phrases.is_empty() { s.set_context_phrases(&phrases, score); }
            // KW: a second, always-on listener Session over the same Models (shared weights), biased to the interrupt words
            let kw: Vec<String> = std::env::var("KW").map(|v| v.split('|').map(String::from).collect()).unwrap_or_default();
            let mut l = if kw.is_empty() { None } else {
                let mut l = tinyasr::Session::new(&m, &a[3], tinyasr::Options { beam: std::env::var("KW_BEAM").ok().and_then(|x| x.parse().ok()).unwrap_or(4), ..Default::default() }).unwrap();
                let k: Vec<&str> = kw.iter().map(|x| x.as_str()).collect();
                l.set_context_phrases(&k, std::env::var("KW_SCORE").ok().and_then(|x| x.parse().ok()).unwrap_or(1.5)); Some(l) };
            let mut heard: Vec<tinyasr::Word> = Vec::new();
            let mut committed: Vec<tinyasr::Word> = Vec::new();
            let mut apply = |ev: Vec<tinyasr::Event>, c: &mut Vec<tinyasr::Word>| for e in ev { match e {
                tinyasr::Event::Commit(w) => c.extend(w), tinyasr::Event::Replace(w) => *c = w, _ => {} } };
            for ch in pcm.chunks(10240) { let ev = s.push(ch); apply(ev, &mut committed); if let Some(l) = l.as_mut() { let ev = l.push(ch); apply(ev, &mut heard); } }
            let tf = Instant::now();
            let ev = s.finish(); apply(ev, &mut committed);
            if let Some(l) = l.as_mut() { let ev = l.finish(); apply(ev, &mut heard); eprintln!("{{\"clip\": \"{}\", \"listener\": \"{}\"}}", esc(&name), esc(&words_text(&heard))); }
            (words_text(&committed), t1.elapsed().as_secs_f64(), Some(tf.elapsed().as_secs_f64()))
        } else {
            let t1 = Instant::now();
            let mut t = tinyasr::Transcription::new(&m, &a[3], beam).unwrap();
            if !phrases.is_empty() { t.set_context_phrases(&phrases, score); }
            t.push(&pcm); t.finish();
            let mut words = Vec::new();
            for ws in t.by_ref() { words.extend(ws); }
            (words_text(&words), t1.elapsed().as_secs_f64(), None)
        };
        let mut fin_s = fin.map(|f| format!(", \"final_s\": {:.4}", f)).unwrap_or_default();
        let nb = m.take_nbest();
        if nb.len() == 1 {  // n-best only for a clip searched as one piece (commands)
            let items: Vec<String> = nb[0].iter().map(|(t, lp)| format!("[\"{}\", {:.4}]", esc(t), lp)).collect();
            fin_s.push_str(&format!(", \"nbest\": [{}]", items.join(", ")));
        }
        println!("{{\"clip\": \"{}\", \"text\": \"{}\", \"decode_s\": {:.4}, \"audio_s\": {:.3}{}}}", esc(&name), esc(&text), dt, pcm.len() as f64 / 16000.0, fin_s);
    }
    eprintln!("{{\"peak_rss\": {}}}", maxrss());
}

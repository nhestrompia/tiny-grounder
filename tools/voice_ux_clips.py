"""Synthetic clip sets for the hands-free listener (voice-ux v1). macOS ``say`` renders to files only (nothing plays).

    planner/.venv/bin/python -m tools.voice_ux_clips [OUT]        # default runs/voice-ux/clips (gitignored)

Sets (each a folder with WAVs and manifest.json; times are seconds in the clip):

* ``complete``: 44 complete-sentence requests, 0.8 s lead-in, 2.5 s after, light room noise.
* ``pause``: 22 requests split by a mid-sentence pause of 0.6-1.2 s, some with a spoken "um" in it
  ("open Safari and ... um ... go to the news"). ``resume_t``: where the second part starts.
* ``background``: one 10-minute clip of podcast/TV-style talk by several voices over pink noise and a hum. None of
  it is addressed to the agent (some sentences use command verbs in passing, as people do on air).
* ``interrupt``: 34 interrupt phrasings across stop / correction / hold / addition / other (not for the agent).

``--heldout`` (default out runs/voice-ux/clips-heldout): the same sentences by three voices never used while tuning
(``HELDOUT_VOICES``), at three rates, over louder noise (-46 / -40 dBFS pink plus a 50 Hz hum), another seed; the
background set is the spaced one only (with the held-out voices, -36 dBFS noise).

Requests are written for this test from general knowledge (apps, settings, sites people name every day), not taken
from any benchmark. The voices are the system's English voices; the noise is generated (seeded).
"""
from __future__ import annotations

import json
import random
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RATE = 16000
VOICES = ["Samantha", "Daniel", "Karen", "Moira", "Fred", "Kathy", "Ralph", "Eddy (English (US))",
          "Flo (English (US))", "Reed (English (US))", "Tessa", "Rishi"]
# held out (``--heldout``): voices never used while tuning, at other rates, over louder noise with a hum
HELDOUT_VOICES = ["Shelley (English (UK))", "Rocko (English (US))", "Tara (English (India))"]
HELDOUT_RATES = [None, 160, 215]

COMPLETE = [
    "Open Safari and go to the news.", "What's the weather in Lisbon?", "Make a note that says buy fresh bread.",
    "Turn on dark mode.", "Set a timer for ten minutes.", "Open my Downloads folder.", "Mute the sound.",
    "Search for vegetarian lasagna recipes.", "Take a screenshot.", "Open Notes.", "Remind me to call the dentist.",
    "Turn the volume down to thirty percent.", "Open the calculator.", "How much is fifty euros in dollars?",
    "Create a new folder called invoices on the desktop.", "Play some relaxing piano music.",
    "Open YouTube and search for guitar lessons.", "What time is it in Tokyo?", "Close this tab.",
    "Turn off the wifi.", "Open System Settings.", "Show me directions to the train station.",
    "Rename the file report to final report.", "Open a new tab.", "Bookmark this page.",
    "Translate good morning into Spanish.", "Open Calendar.", "Add milk to my shopping list.",
    "Could you open the Music app?", "Please open TextEdit.", "Can you check the weather in Berlin?",
    "Find my file called budget.", "Go to wikipedia dot org.", "Zip the photos folder.",
    "Turn on do not disturb.", "Open Finder.", "Set an alarm for seven in the morning.",
    "Show me today's top headlines.", "Mark the reminder buy stamps as done.", "Open the Reminders app.",
    "What does ephemeral mean?", "Increase the brightness.", "Copy the notes file to Documents.",
    "Open Maps and find coffee near me.",
]
PAUSE = [
    ("Open Safari and", "go to the news."), ("Make a note that says", "pick up the dry cleaning."),
    ("Set a timer for", "twenty minutes."), ("What's the weather in", "Barcelona tomorrow?"),
    ("Open my Documents folder and", "find the tax file."), ("Search for", "cheap flights to Rome."),
    ("Turn the volume", "down a little."), ("Create a folder called", "travel plans."),
    ("Open YouTube and", "play some jazz."), ("Remind me to", "water the plants tonight."),
    ("How much is a hundred dollars in", "Japanese yen?"), ("Open Notes and", "make a new note."),
    ("Translate thank you very much into", "Italian."), ("Show me directions to", "the nearest pharmacy."),
    ("Rename the file draft to", "draft two."), ("Go to the BBC website and", "open the sport section."),
    ("Add a reminder to", "pay the electricity bill."), ("Play the latest episode of", "the daily news podcast."),
    ("Open the calendar and", "add lunch with Sam on Friday."), ("Set an alarm for", "six thirty."),
    ("Take a screenshot and", "save it on the desktop."), ("Turn on", "night shift."),
]
BACKGROUND = [
    "Welcome back to the show, it's great to have you with us again this week.",
    "So I was talking to my brother yesterday about the game, and he had a completely different take.",
    "Honestly, the traffic on the way in this morning was something else.",
    "What a match that was. Nobody saw that ending coming.",
    "You should open a window when it gets that hot, it makes a real difference.",
    "The market went up a little in the afternoon, but analysts say it won't last.",
    "And then the weather turned really cold, right in the middle of the parade.",
    "Let's take a quick look at the numbers from last quarter before we go to the break.",
    "I think the real question is whether people actually want this.",
    "My grandmother used to make the best bread, she never measured anything.",
    "Stay with us, after the break we'll talk to a chef from the coast.",
    "The new season starts in March, and the first episode is supposed to be incredible.",
    "If you ask me, the old version was better, but that's just my opinion.",
    "Scientists found that people sleep better when the room is a little cooler.",
    "We tried to book a table, but the place was full until next month.",
    "He told me to turn left at the bakery, and of course I turned right.",
    "It's been raining for three days straight in the north of the country.",
    "Our next guest has written four books about gardening on small balconies.",
    "Check out the show notes for the links we mentioned today.",
    "I mean, who even uses a fax machine anymore?",
    "The team played well in the first half and then completely fell apart.",
    "Remember to drink enough water, especially when you're out in the sun.",
    "They opened a new library downtown, and it's beautiful inside.",
    "Researchers say the bridge will take another two years to finish.",
    "I never know what to cook on a Tuesday night, it's always pasta.",
    "So what's the point of all this, you might ask. Well, let me explain.",
    "That song was everywhere the summer I turned sixteen.",
    "In other news, the city council voted to extend the bike lanes.",
    "The prices at the farmers market have gone up again this year.",
    "Make sure you subscribe so you don't miss the next episode.",
    "We'll be right back after these messages.",
    "The museum is free on the first Sunday of every month.",
    "You know what, I actually agree with you on that one.",
    "The film is three hours long, but it doesn't feel like it.",
    "She set a new record in the hundred meters last night.",
    "Turning to sport, the final will be played on Saturday evening.",
    "I left my umbrella on the train again, the third time this year.",
    "The recipe calls for two cups of flour and a pinch of salt.",
    "People keep asking me how I find the time to read so much.",
    "The forecast says it should clear up by the weekend.",
    "Did you hear about the new restaurant that opened by the river?",
    "Our producer just reminded me that we're running out of time.",
    "The kids loved the zoo, especially the penguins.",
    "When I was young we didn't have phones, we just went outside.",
    "That's all for today, thanks for listening, and see you next week.",
    "Tonight's documentary follows a family of foxes through the winter.",
    "Some people say coffee is bad for you, others say it's fine.",
    "The trains will run on a reduced timetable during the holidays.",
    "I've been meaning to learn the piano for years now.",
    "The election results should be in by midnight.",
]
INTERRUPT = [
    ("stop", "Stop."), ("stop", "Never mind."), ("stop", "Cancel that."), ("stop", "Forget it."),
    ("stop", "Okay, that's enough."), ("stop", "No no no, stop."), ("stop", "Actually, don't bother."),
    ("correction", "No, the other one."), ("correction", "Not that, the blue one."), ("correction", "Actually, Lisbon."),
    ("correction", "Wait, no, I meant Notes."), ("correction", "That's not what I asked for."),
    ("correction", "Oops, wrong one."), ("correction", "Make it twenty minutes instead."),
    ("correction", "No, open Calendar instead."),
    ("hold", "Wait."), ("hold", "Hang on."), ("hold", "One sec."), ("hold", "Hold on a minute."),
    ("hold", "Wait a second."), ("hold", "Give me a moment."),
    ("addition", "And also mute it."), ("addition", "Then make a note that says done."),
    ("addition", "Oh, and turn on dark mode too."), ("addition", "After that, open the calendar."),
    ("addition", "Also take a screenshot."), ("addition", "And then close the tab."),
    ("other", "Honey, where did you put my keys?"), ("other", "I'll be there in five minutes."),
    ("other", "Yeah, I know, I saw it yesterday."), ("other", "Mm-hmm."), ("other", "The dog needs to go out."),
    ("other", "No idea, ask your dad."), ("other", "That movie was so good."),
]


SHORT = ["Stop.", "Cancel.", "Mute.", "Pause.", "Yes.", "No.", "Mm-hmm.", "Okay."]


def make_short(out: Path, heldout: bool = False) -> dict[str, int]:
    """One-word commands, every voice (held out: every voice at every rate), 0.5 s lead, the set's noise."""
    import numpy as np

    rng = np.random.default_rng(13 if heldout else 5)
    voices, rates = (HELDOUT_VOICES, HELDOUT_RATES) if heldout else (VOICES, [None])
    d = out / "short"
    d.mkdir(parents=True, exist_ok=True)
    man, k = [], 0
    for voice in voices:
        for r in rates:
            for text in SHORT:
                sp = say(text, voice, rate_wpm=r)
                x = np.concatenate([sil(0.5), sp, sil(2.5)])
                x = room(x, rng, level=(-46.0, -40.0)[k % 2], hum=0.003) if heldout else room(x, rng)
                write(d / f"s{k:03d}.wav", x)
                man.append({"file": f"s{k:03d}.wav", "text": text, "voice": voice, "rate": r, "speech_start": 0.5,
                            "speech_end": round(0.5 + len(sp) / RATE, 3)})
                k += 1
    (d / "manifest.json").write_text(json.dumps(man, indent=1))
    return {"short": len(man)}


def say(text: str, voice: str, rate_wpm: int | None = None):
    import numpy as np

    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "x.wav"
        cmd = ["say", "-v", voice, "-o", str(out), "--data-format=LEI16@16000"]
        if rate_wpm:
            cmd += ["-r", str(rate_wpm)]
        subprocess.run(cmd + [text], check=True)
        with wave.open(str(out)) as w:
            x = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
    return trim(x)


def trim(x, threshold_db: float = -45.0):
    """Cut the synthesizer's own leading/trailing silence, so the manifest's speech times are exact."""
    import numpy as np

    step = RATE // 100
    e = np.array([float(np.mean(x[i:i + step] ** 2)) for i in range(0, len(x), step)]) + 1e-12
    loud = np.where(10 * np.log10(e / e.max()) > threshold_db)[0]
    if not len(loud):
        return x
    return x[loud[0] * step:min(len(x), (loud[-1] + 1) * step)]


def pink(n: int, rng):
    import numpy as np

    white = rng.standard_normal(n)
    f = np.fft.rfft(white)
    k = np.arange(len(f))
    k[0] = 1
    y = np.fft.irfft(f / np.sqrt(k), n)
    return (y / (np.abs(y).max() + 1e-9)).astype(np.float32)


def at_db(noise, level_dbfs: float):
    import numpy as np

    rms = float(np.sqrt(np.mean(noise ** 2))) + 1e-12
    return noise * (10 ** (level_dbfs / 20) / rms)


def write(path: Path, x) -> None:
    import numpy as np

    pcm = (np.clip(x, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.tobytes())


def sil(seconds: float):
    import numpy as np

    return np.zeros(int(seconds * RATE), dtype=np.float32)


def room(x, rng, level: float = -55.0, hum: float = 0.0):
    import numpy as np

    y = x + at_db(pink(len(x), rng), level)
    if hum:
        t = np.arange(len(x)) / RATE
        y = y + (hum * np.sin(2 * np.pi * 50 * t) + hum / 2 * np.sin(2 * np.pi * 100 * t)).astype(np.float32)
    return y


def make(out: Path, only: str = "", heldout: bool = False) -> dict[str, int]:
    import numpy as np

    global VOICES
    rng = np.random.default_rng(11 if heldout else 7)
    pick = random.Random(11 if heldout else 7)
    counts = {}
    rates: list[int | None] = [None]
    noisy = room
    if heldout:
        VOICES, rates = list(HELDOUT_VOICES), list(HELDOUT_RATES)
        n = [0]

        def noisy(x, rng):  # louder noise than the tuned sets (-55 dBFS), alternating -46 / -40 dBFS, plus a hum
            n[0] += 1
            return room(x, rng, level=(-46.0, -40.0)[n[0] % 2], hum=0.003)

    def speak(text: str, i: int):
        return say(text, VOICES[i % len(VOICES)], rate_wpm=rates[(i // len(VOICES)) % len(rates)])
    # complete sentences
    d = out / "complete"
    d.mkdir(parents=True, exist_ok=True)
    man = []
    for i, text in enumerate(COMPLETE):
        voice = VOICES[i % len(VOICES)]
        sp = speak(text, i)
        x = np.concatenate([sil(0.8), sp, sil(2.5)])
        write(d / f"c{i:02d}.wav", noisy(x, rng))
        man.append({"file": f"c{i:02d}.wav", "text": text, "voice": voice, "speech_start": 0.8,
                    "speech_end": round(0.8 + len(sp) / RATE, 3)})
    (d / "manifest.json").write_text(json.dumps(man, indent=1))
    counts["complete"] = len(man)
    # mid-sentence pauses
    d = out / "pause"
    d.mkdir(parents=True, exist_ok=True)
    man = []
    for i, (a, b) in enumerate(PAUSE):
        voice = VOICES[(i * 5) % len(VOICES)]
        r = rates[i % len(rates)]
        pa, pb = say(a, voice, rate_wpm=r), say(b, voice, rate_wpm=r)
        gap = round(pick.uniform(0.6, 1.2), 2)
        parts, desc = [sil(0.8), pa], f"{a} ... {b}"
        if i % 2:  # half of them think aloud: "um" in the middle, each silence 0.6-1.2 s
            um = say("um", voice, rate_wpm=r)
            gap2 = round(pick.uniform(0.6, 1.2), 2)
            parts += [sil(gap), um, sil(gap2)]
            desc = f"{a} ... um ... {b}"
            gaps = [gap, gap2]
        else:
            parts += [sil(gap)]
            gaps = [gap]
        resume = sum(len(p) for p in parts) / RATE
        parts += [pb, sil(2.5)]
        x = np.concatenate(parts)
        write(d / f"p{i:02d}.wav", noisy(x, rng))
        man.append({"file": f"p{i:02d}.wav", "text": desc, "voice": voice, "gaps": gaps, "first_end": round(0.8 + len(pa) / RATE, 3),
                    "resume_t": round(resume, 3), "speech_end": round(resume + len(pb) / RATE, 3)})
    (d / "manifest.json").write_text(json.dumps(man, indent=1))
    counts["pause"] = len(man)
    # background: 10 minutes of talk over noise (held out: only the spaced version below)
    d = out / "background"
    d.mkdir(parents=True, exist_ok=True)
    segs, total, k = [sil(1.0)], 1.0, 0
    order = list(range(len(BACKGROUND)))
    while total < 600.0 and not heldout:
        if k % len(order) == 0:
            pick.shuffle(order)
        text = BACKGROUND[order[k % len(order)]]
        voice = VOICES[pick.randrange(len(VOICES))]
        sp = say(text, voice, rate_wpm=pick.choice([None, 170, 200, 220]))
        gap = sil(pick.uniform(0.25, 1.6))
        segs += [sp * pick.uniform(0.5, 1.0), gap]
        total += (len(sp) + len(gap)) / RATE
        k += 1
    x = np.concatenate(segs)[: 600 * RATE] if not heldout else sil(1.0)
    t = np.arange(len(x)) / RATE
    hum = 0.004 * np.sin(2 * np.pi * 60 * t) + 0.002 * np.sin(2 * np.pi * 120 * t)
    x = x + at_db(pink(len(x), rng), -38.0) + hum.astype(np.float32)
    if not heldout:
        write(d / "bg10min.wav", x)
        (d / "manifest.json").write_text(json.dumps([{"file": "bg10min.wav", "seconds": len(x) / RATE, "sentences": k}], indent=1))
        counts["background_sentences"] = k
    else:
        d.rmdir()
    # the same talk with 2.4-3.0 s between sentences: every sentence is its own turn (a harder test of the filter)
    if not (out / "background_spaced" / "bg10min_spaced.wav").exists() or "--all" in sys.argv:
        segs, total, k = [sil(1.0)], 1.0, 0
        while total < 600.0:
            if k % len(order) == 0:
                pick.shuffle(order)
            text = BACKGROUND[order[k % len(order)]]
            voice = VOICES[pick.randrange(len(VOICES))]
            sp = say(text, voice, rate_wpm=pick.choice([None, 170, 200, 220] if not heldout else rates))
            gap = sil(pick.uniform(2.4, 3.0))
            segs += [sp * pick.uniform(0.5, 1.0), gap]
            total += (len(sp) + len(gap)) / RATE
            k += 1
        x = np.concatenate(segs)[: 600 * RATE]
        t = np.arange(len(x)) / RATE
        x = x + at_db(pink(len(x), rng), -38.0 if not heldout else -36.0) + (0.004 * np.sin(2 * np.pi * 60 * t)).astype(np.float32)
        (out / "background_spaced").mkdir(parents=True, exist_ok=True)
        write(out / "background_spaced" / "bg10min_spaced.wav", x)
        (out / "background_spaced" / "manifest.json").write_text(json.dumps([{"file": "bg10min_spaced.wav", "seconds": len(x) / RATE, "sentences": k}], indent=1))
        counts["background_spaced_sentences"] = k
    # interrupts
    d = out / "interrupt"
    d.mkdir(parents=True, exist_ok=True)
    man = []
    for i, (kind, text) in enumerate(INTERRUPT):
        voice = VOICES[(i * 7) % len(VOICES)]
        sp = speak(text, i * 7)
        x = np.concatenate([sil(0.5), sp, sil(2.5)])
        write(d / f"i{i:02d}.wav", noisy(x, rng))
        man.append({"file": f"i{i:02d}.wav", "kind": kind, "text": text, "voice": voice, "speech_start": 0.5,
                    "speech_end": round(0.5 + len(sp) / RATE, 3)})
    (d / "manifest.json").write_text(json.dumps(man, indent=1))
    counts["interrupt"] = len(man)
    return counts


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    heldout, short = "--heldout" in argv, "--short" in argv
    argv = [a for a in argv if not a.startswith("--")]
    out = Path(argv[0]) if argv else REPO / "runs" / "voice-ux" / ("clips-heldout" if heldout else "clips")
    print(json.dumps(make_short(out, heldout) if short else make(out, heldout=heldout)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

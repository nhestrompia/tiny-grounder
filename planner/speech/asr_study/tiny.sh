#!/bin/bash
# tiny.sh NAME PACK BEAM [VAR=value ...]  -> decodes the test set (and LibriSpeech with LIBRI=1) with TinyASR,
# writes $R/out/tiny-NAME.jsonl.  M = scratch dir with tinyasr-run/ (built) and tinyasr-models/*.tzf + silero_vad.onnx;
# R = runs/asr-study.  Runner env: CTX (per-clip TSV from make_ctx.py), CTX_SCORE, PAD_MS, STREAM=1,
# TINYASR_MIN_TOKENS / TINYASR_MAX_PHRASES (context-env.patch), TINYASR_NBEST=1 (nbest.patch: top-8 hypotheses per clip),
# KW="Stop|Cancel|..." (a second always-on listener Session on the same loaded model; KW_SCORE, KW_BEAM).  PARA = tinypar model, "-" for none.
: "${M:?set M}" "${R:?set R}"
name=$1; pack=$2; beam=$3; para=${PARA:--}; shift 3
files=$(ls $R/test/*.wav; [ -n "$LIBRI" ] && ls $R/libri/*.wav)
env "$@" nice -n 15 $M/tinyasr-run/target/release/tinyasr-run $M/tinyasr-models/$pack.tzf $M/tinyasr-models/silero_vad.onnx en $beam 4 $para $files > $R/out/tiny-$name.jsonl 2> $R/out/tiny-$name.err
echo "{\"_meta\": $(tail -1 $R/out/tiny-$name.err | sed 's/^{//;s/}$//' | sed 's/^/{/;s/$/}/'), \"loadavg\": \"$(sysctl -n vm.loadavg)\"}" >> $R/out/tiny-$name.jsonl

#!/bin/zsh
# Fused bf16 model -> GGUF -> Q4_0 and Q4_K_M with the pinned llama.cpp build (7b923e60a).
#   LLAMA_CPP=<llama.cpp checkout at 7b923e60a> CONVERT_PY=<python with its convert requirements, transformers 5.x> \
#   planner/finetune/export_gguf.sh <fused-dir> <out-prefix> [bf16|q8_0]
# The intermediate defaults to bf16. On a host short of disk (the fused model and a bf16 GGUF together need ~20 GB for
# E2B) pass q8_0: the 4-bit files are then requantized from Q8_0 (llama-quantize --allow-requantize), and the
# intermediate is deleted once both are written.
set -euo pipefail
FUSED=$1; OUT=$2; MID=${3:-bf16}
mkdir -p "$(dirname $OUT)"
PYTHONPATH=$LLAMA_CPP/gguf-py $CONVERT_PY $LLAMA_CPP/convert_hf_to_gguf.py "$FUSED" --outtype $MID --outfile "$OUT-$MID.gguf"
extra=(); [[ $MID == bf16 ]] || extra=(--allow-requantize)
for q in Q4_0 Q4_K_M; do llama-quantize $extra "$OUT-$MID.gguf" "$OUT-$q.gguf" $q; done
shasum -a 256 "$OUT"-*.gguf

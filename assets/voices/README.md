# Reference voices

Reference audio for the Chatterbox TTS engine.

| File | What it is |
|---|---|
| `p241_vits_source.wav` | Raw render of VCTK speaker p241 from Coqui VITS (`tts_models/en/vctk/vits`), 22.05 kHz. |
| `ref_p241_clean.wav` | `p241_vits_source.wav` pitch-flattened with Praat PSOLA (Stylize, 0.5 semitones). |

`ref_p241_clean.wav` has md5 `84d201496b4ba6601583dec45e1ee29c`. Rebuild it with:

    python scripts/build_reference.py stylize assets/voices/p241_vits_source.wav /tmp/ref.wav

This needs `praat-parselmouth` and is byte-reproducible. Re-rendering the source
(`build_reference.py vits`) is not: VITS samples noise, so the source is checked in.

## Attribution

- **VCTK Corpus 0.92**, licensed **CC BY 4.0**. Yamagishi, Veaux and MacDonald,
  CSTR, University of Edinburgh, 2019. The VITS model was trained on it.
- **Coqui `tts_models/en/vctk/vits`**, Apache-2.0 per the coqui-tts `.models.json`.
- The sentences synthesised for the source were written for this project.
  The XTTS v2 licence (CPML) does not apply to these files.

## Fine-tuned Chatterbox voice (`ft1600`)

The fine-tuned voice lives outside git, in `data/voices/ft1600/` (gitignored, in the nightly backup).
`ft1600.sha256` lists its seven files; verify a directory with `make check-voice`
(`CHATTERBOX_VOICE_DIR=/abs/path make check-voice` for another location, such as from a git worktree).

| File | Where it came from |
|---|---|
| `checkpoint/t3_cfg.safetensors` | The fine-tuned T3 checkpoint (step 1600). |
| `checkpoint/s3gen.safetensors`, `ve.safetensors`, `tokenizer.json`, `conds.pt` | The stock Chatterbox files from the Hugging Face cache, copied in. |
| `s3gen_reference.wav` | The `+1.00` pitch-widened render of VCTK p241. |
| `t3_reference.wav` | The `C_xtts3_psola` reference. |

Copy real files: do not use symlinks, because the HF-cache links break when the cache moves.
`t3_reference.wav` must never be committed; only the checksum manifest is tracked.

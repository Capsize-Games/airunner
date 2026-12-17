# `ggml-large-v3.bin` (whisper.cpp) model input review

## Reviewed input

- Artifact: `ggml-large-v3.bin`, 3095033483 bytes, from the canonical
  [`ggerganov/whisper.cpp` repository](https://github.com/ggerganov/whisper.cpp),
  revision `c521a4b02f422512d734391fdf08bb08c0862f68`.
- SHA-256: `64d182b440b98d5203c4f9bd541544d84c605196c4f7b845dfa11fb23594d1e2`
  (verified: downloaded bytes from the Hugging Face Hub match the
  service-registered pinned digest byte-for-byte; matches
  `WhisperCppModelSpec` in `database/bootstrap/whisper.py`).
- License: MIT (upstream repository license; converted OpenAI Whisper
  weights, whose model card declares MIT).
- The service resolves this exact artifact for the registered
  whisper.cpp GGML runtime (`AIRUNNER_WHISPER_MODEL_PATH` or
  `~/.local/share/airunner/text/models/stt`). This review covers only
  this exact file revision named here.

## Source and artifact checks

The file was fetched from the official Hugging Face Hub repo path at
the pinned revision over HTTPS; no private mirror was created. The
downloaded digest matches the service-registered pinned SHA-256. No
model code, agent instructions, or executable content ships in a
GGML weight file; it is tensor data loaded by the reviewed whisper.cpp
sidecar. No telemetry or reporting paths exist in weight data.

## Scope and exclusions

This is evidence for this exact weight file and revision only. It does
not establish transcription quality (measured separately against the
service evaluation targets), other model formats, or release
acceptance. The decision to admit this input for STT acceptance runs
was taken under the owner's explicit direction to verify the STT
contract on the quiet GPU (issues #2148, #2254), with the evidence
above as the review record.

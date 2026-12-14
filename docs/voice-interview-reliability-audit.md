# Live voice interview pipeline audit

## Pipeline before changes

The authenticated browser creates the saved question state, negotiates a
SmallWebRTC connection, and streams its microphone to
`transport.input()`. The backend pipeline was:

```text
SmallWebRTC input
  → Deepgram STT (interim results enabled; endpointing left to provider defaults)
  → user context aggregator (Silero VAD, default 200 ms start/stop debounce)
  → live turn processor (reads the latest user message from LLMContextFrame)
  → Groq LLM
  → Cartesia TTS (default sentence aggregation)
  → SmallWebRTC output
  → assistant context aggregator
```

The user aggregator, rather than the React page, decides when a turn is final.
The turn processor sees the resulting context frame, calls the A8 engine in a
worker thread, and persists the answer before forwarding the frame to Groq.
The A8 engine fingerprints `(interview, current question, normalized answer)`,
stores the answer, asks Groq whether to follow up, and either returns that
follow-up or marks the next saved question active. Follow-ups are capped at
two. The page polls persisted live state every 2.5 seconds and can reconnect to
an in-progress interview.

## Findings

- Each answer could incur a separate synchronous Groq follow-up decision
  before the normal Groq spoken response. This is an additional model round
  trip on the response path.
- Silero and Deepgram had no app-level endpointing configuration. Silero's
  installed default stop debounce is 200 ms, which is too aggressive for
  natural pauses inside spoken answers.
- The turn processor deduplicated by transcript text for the entire connection.
  An identical answer on a later question could therefore be dropped even
  though the database fingerprint correctly includes the question ID.
- The saved-question flow worked through the A8 engine, but an uninterrupted
  spoken closing turn did not transition the interview record to `completed`.
- No code in the checked-in live page used the five deprecated callback names
  from the report. It did not subscribe to transcript, bot-output, interruption,
  or microphone-level events either.
- The installed Cartesia service defaults to sentence aggregation and documents
  about 200–300 ms of buffering per sentence. The pipeline contains no explicit
  text truncation. Partial playback cannot be attributed to a provider defect
  without a live call trace; interruption and TTS completion were not surfaced
  in the app before these changes.

## Changes and remaining measurements

The pipeline now configures Deepgram endpointing and Silero stop debounce from
`VOICE_ENDPOINTING_MS` (600 ms by default), processes only aggregated finalized
user-context turns, deduplicates repeated context frames by user-message count,
and logs privacy-safe timing markers across STT, turn processing, Groq, TTS and
playout. An uninterrupted assistant turn in the `closing` stage completes the
interview. The browser uses the installed client equivalents `onUserInput`,
`onBotOutput`, `onClientUserAudioLevel`, and the current speaking/interruption
events.

Automated tests do not measure provider latency or prove microphone delivery,
Deepgram recognition quality, or audible Cartesia completion. Those require a
real browser call with configured credentials and microphone hardware. Timing
logs are available to collect that evidence without recording transcript text
or credentials.

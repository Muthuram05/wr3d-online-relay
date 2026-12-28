# Native protocol 4

Transport: secure WebSockets at `/play`, normally port 443, for Render deployment.
Raw TLS is also supported. Local development may use plain WS or TCP. WebSocket
messages are binary and carry the same framed byte stream; no image data is sent. Integers and floats use big-endian
byte order. A frame is a four-byte unsigned payload length, a one-byte kind, then
the payload. Length includes kind; it must be 1–524288 inclusive. Parsers must
handle partial headers/bodies and multiple messages in one socket read.

## Kind 1: UTF-8 JSON control

Only JSON objects, at most 262144 bytes. Build identifier: `wr3d-native-4`.

| Direction | Operation | Fields / meaning |
|---|---|---|
| Client → relay | `create` | `build`, `name`, `capacity` integer 2–6 |
| Client → relay | `join` | `build`, `name`, `room` eight-character code |
| Relay → client | `welcome` | `build`, `room`, `id` (host 0, guests 1–5) |
| Relay → room | `room` | `room`, `capacity`, `epoch`, `running`, `members` |
| Host → relay | `prepare` | `recipe` object and `roster` array |
| Relay → room | `prepare` | Above, plus assigned `epoch` |
| Client → relay | `ready` | `epoch`; client must validate/load models first |
| Client → relay | `select` | `epoch`, `wrestler` from roster |
| Host → relay | `start` | Requires ≥2 members, all loaded and selected |
| Relay → room | `start` | `epoch` |
| Client → relay | `pause` | Requests host to toggle the native pause state |
| Relay → host | `pause` | Authenticated requester's `id` |
| Host → relay | `finish` | Current `epoch`, roster `winner` (0 for draw), `minutes` 0–999, `seconds` 0–59 |
| Relay → room | `finished` | Validated result with name taken from roster; resets match |
| Host → relay | `stop` | Ends current match, retains room |
| Relay → room | `stopped` | `message`; clears ready flags/choices |
| Client → relay | `leave` | Closes connection |
| Relay → guests | `closed` | Host left, room removed |
| Client → relay | `ping` | `time` echoed in `pong` |
| Relay → client | `error` | Recoverable `message` |

Member records contain `id`, `name`, `wrestler` (0 before selection), and `ready`.
Roster records contain `slot` (1–100), `name` (≤60 characters), and `team`.
The server prevents two members from owning the same wrestler. A roster may
contain more than six wrestlers; unselected participants remain host-controlled
AI. Teams use the original match's team membership, not a separate team editor.

Clients may prepare/load only allowed fields in `NativeState.CONFIG` and its
character whitelist. Do not dynamically assign arbitrary properties supplied by
a network peer. No game executable, texture, save file, payment flag, or account
credential is transmitted. A model-layout signature detects unsupported mismatches;
it is a compatibility check, not a cryptographic authenticity check.

## Kind 2: player input

Client payload: `epoch:uint32`, `sequence:uint32`, `mask:uint16`,
`cameraAngle:float32`, exactly 14 bytes. Relay-to-host payload adds the
authenticated sender's `id:uint8` at the beginning (15 bytes). The current test
uses a shared camera pose, so the camera angle is reserved and sent as zero.

Mask bits: 1 up, 2 down, 4 left, 8 right, 16 attack, 32 grapple, 64 run,
128 pick up, 256 taunt, 512 change focus. Multiple bits may be held together.
The native game remains responsible for its original button combinations.

Sequence numbers start at 1, increase within an epoch, and must not wrap; start
a new room before exhausting uint32. Duplicate/older sequences are dropped.
Send while held and at least every 100 ms; send zero immediately on release.
The Android host releases inputs older than 350 ms. Forcibly stopped/closed
matches must release all inputs.

## Kind 3: host state

Only host 0 may publish state, and only after a successful `start`. Payload begins
with `epoch:uint32`, `sequence:uint32`. The remainder is the fixed native schema
implemented by `NativeState.encode/decode`: model-layout signature, player count,
ordered match values, ordered player values, team legal/fall counts, model count,
and model records. Each model record contains parent ID, visibility, animation frame and 12 floats
for an affine local transform. Assets and 3D rendering stay on each phone.

The final bounded appendix contains ambient-light RGB, native speech visibility,
two UTF dialogue lines (maximum 512 characters each), their colors, dialogue
focus/tutorial timing, blackout opacity, original commentary visibility/text/positions/colors,
and up to 32 sound events. Recipe and binary state schema are version 4; both
phones and the relay must use this build. A sound event
contains a whitelisted original sound identifier plus X, Z and volume. The guest
plays its own bundled sound; no image frames or audio samples cross the network.
The exact field order and validation are in `NativeState.encode/decode`.

The relay forwards this bounded payload without deserializing game objects. The
guest checks lengths, finite values, model count/signature and parent cycles.
Receivers replace their one pending state with the newest state; controls use a
separate bounded FIFO. TCP's own send buffer can still delay delivery under loss.
No rollback or input prediction is provided by this protocol revision.

The room service trusts the host's game simulation. It is not a competitive
anti-cheat service. TLS verifies the server certificate and protects the network
connection; room codes provide invitation access without account sign-in.

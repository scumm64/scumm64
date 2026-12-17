# Text compression for global-script messages: spike results (2026-10-21)

**Status: SPIKE ONLY** (2026-10-21), not built; the spike scripts were
removed from the repo. Measured offline on the real messages: compressing
message text would not make the game feel slower, and it is worth ~20 KB on
MI1 cart 1 (about one EF bank). The space figures below (free space, blob
sizes) are stale.

Context: after the cart-1 space work (bank-4 tail and name-bank padding;
per-cart global-script pruning), cart 1 has ~55 KB free.
Text is the largest reclaimable pool that costs no content: the inline
messages are **57 KB of the 124 KB canonical global-script blob** (bytecode
67 KB).

## What was measured

Every inline message of the canonical blob: 1,614 messages in 72 scripts.
That is 53.8 KB of strings (with their NULs) plus 3.3 KB of per-script offset
tables.  Median message 29 chars, p90 59, max 146.

The message encoding is simple, which keeps any scheme simple:
- printable ASCII `$20-$7E`;
- `$FE` = forced newline (bmptext.c);
- `$01 X` = variable escape, where X is any byte, `$00` included.  That last
  case is the "getInt var_idx 0x0 collides with string terminator" warning
  from the converter.

So a compressor must keep each `$01 X` pair atomic.  Every other byte value
except `$00` is free to use as a token: about 155 codes.

## Compression

| Scheme | Size | |
|---|---|---|
| raw strings | 53,771 B | |
| zx02 per message (decompressor already in bank 18, `util/dzx0.s`) | 55,288 B | **103%: grows**. Messages are too short for LZ to find matches inside one message. |
| **BPE**, one shared dictionary, 158 tokens | 30,026 B + 316 B dictionary = **30,342 B** | **56%, -23.4 KB** |

BPE = byte-pair encoding.  Repeatedly replace the most frequent adjacent
symbol pair with a fresh token, never pairing across a `$01 X` escape, until
the codes run out or no pair occurs 3+ times.  Tokens nest at most **4 deep**.
Random access per message is kept: each message is still one string, found
through the same offset table, so only the bytes shrink.

On the **126 scripts MI1 cart 1 packs** (pruned set): 46,246 B of strings
become 26,196 B including the dictionary, **-20,050 B**.

**Bank effect (an estimate, not repacked):** cart 1's scripts are 106,007 B
in 7 banks today.  SC_056 is 15.9 KB, 11.4 KB of it messages; even compressed
it stays above 8 KB, so it keeps its dedicated 16 KB bank.  The other ~90 KB
shrinks by roughly 15 KB.  That should fit 10 images instead of 12, so
**7 banks -> 6, one bank (16 KB) freed**.  Confirm by repacking
(`pack_entries` in `tools/build/build_global_scripts.py`) before relying on it.

## Speed: it would not feel slower

The decoder (`tools/spikes/text_bpe/dec.s`) was assembled with ca65 and run
cycle-exact in py65 over all 1,614 messages.  Its output was checked byte for
byte against the original strings.  The baseline is the plain copy loop that
moves an uncompressed message into the buffer today.

| | cycles/char | median message | worst message (146 chars) |
|---|---|---|---|
| plain copy (today) | 17.6 | ~500 cyc | 2,503 cyc |
| **BPE decode** | **56.0** | **1,626 cyc** | **8,118 cyc = 8.2 ms, 0.41 PAL frame** |

That is **+38 cycles per character, at most +5.6 ms per message**, paid once
when the message is fetched, not per frame.  For scale:
- A main-loop pass is 130-250 ms (measured while profiling the scroll path),
  so the worst case is under a twentieth of one pass.
- The renderer draws every glyph into the bitmap, which costs far more than
  38 cycles per character.  This was not measured here, but the decode
  disappears inside it.

The decoder is 70 B of code, plus the dictionary as two half tables
(`PAIR_L` / `PAIR_R`).  The spike used two 256 B tables indexed by token code
for simplicity; packed with an offset it is 2 x 158 = 316 B.  Recursion is
`jsr` on the hardware stack: depth 4 = 8 stack bytes plus the pushed right
halves.

## How it would be built (not started)

- **Converter:** `build_inline_messages()` (`tools/build/build_global_scripts.py`)
  writes encoded strings.  The offset table, the 16-bit-count form for
  >255 messages, and the NUL terminator are unchanged.
  - The dictionary is trained once per game on the whole corpus, so every
    cart and blob shares it.
  - Add a converter check that every expanded message still fits the 164 B
    `MSG_BUFFER`; the encoded form is shorter, so the existing size check no
    longer guards the expanded length.
- **Engine:** `conv_fetch_global_impl` (`game/conv_fetch_global.s` since 2026-10-30, bank 18) copies
  the string into `MSG_BUFFER`.  That copy becomes the decode loop.  The
  dictionary goes in bank 18 too, where the fetch already runs.
  - Every reader downstream of `MSG_BUFFER` (renderer, dialogue, the `$01 X`
    escape expansion) sees exactly today's bytes.
- **Escapes:** `$01 X` must also stay atomic in the encoder's symbol split.
  The X = `$00` case already collides with the terminator.  Resolving that
  collision is a separate, pre-existing issue; the encoder just has to keep
  it working as today.
- **Tools that read message text** from the blob (dialogue audits, replay
  tooling, `disasm_mi64.py --messages`) would need the dictionary to show
  plain text.

## Open questions

- **Room-bundle messages** (room scripts' own message tables) are a separate
  pool, not measured.  They come from the same game text, so the same
  dictionary likely applies.  Size them before deciding scope.
- **Bigger dictionaries:** 158 single-byte tokens is the free code space.  A
  two-byte token escape, or a word-level dictionary, could go further at
  some decode cost.  Not explored.
- **Whether the bank actually frees:** this needs a repack, see the estimate
  above.

## Reproduce

The spike was removed from the tree with the other one-off spikes; get it
back with `git log -- tools/spikes/text_bpe` and check out the last commit
that has it.

```
cd tools/spikes/text_bpe
python3 ratio.py              # compression table; writes $TMPDIR/bpe.pkl
ca65 -o $TMPDIR/dec.o dec.s && ld65 -t none -o $TMPDIR/dec.bin $TMPDIR/dec.o
python3 bench.py              # cycle table (needs py65; checks every message)
```

`msgs.py` extracts the messages from the canonical blob through `GamePaths`
(`SCUMM64_GAME` selects the game).

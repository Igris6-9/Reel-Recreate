# How Reel Recreate works, and how it was built

By IGR!S

This page explains the whole project: the idea, every step, every file and the choices behind them.

## The idea

Rebuilding a reel by hand means finding every cut, typing every word, guessing the font and matching the timing. A video model can describe a reel, but it is bad at exact numbers.

So the work is split:

- **The AI reads.** It says which words are on the screen, roughly where and when, the colour, and which font it looks like.
- **Code measures.** It finds the exact frame of each cut, the exact box of the letters and the exact first and last frame of each text.
- **Premiere stays in charge.** The result is a normal timeline with real text clips, not a flat video.

## From link to timeline

| Step on the screen | What happens | File |
| --- | --- | --- |
| Downloading video | `yt-dlp` gets the reel, up to Full HD and 3 minutes. An uneven frame rate is made steady first, because Premiere needs whole frames. | `download.py`, `media.py` |
| Extracting audio | FFmpeg saves the original sound as WAV. | `media.py` |
| Making cuts | Each frame is compared with the next one, in colour and in shape. A cut is a change that stands out from the frames around it. | `media.py` |
| Reading text | Numbered frames are placed on contact sheets and sent to the AI. It returns the words as structured data. | `planner.py`, `ai.py` |
| Matching text timing | A second look gives a better box. Code then finds the letters by colour and follows their edges from frame to frame. | `planner.py` |
| Adding effects | Fades from or to black become a black picture with opacity key frames. | `media.py`, `build.py` |
| Adding texts | Words are sized to the measured boxes. A guide video without the old words is made, so your new text is not doubled. | `fonts.py`, `build.py` |
| Building Premiere file | The timeline is written as XML. | `premiere_xml.py` |

### Finding cuts

`find_cuts` looks at two numbers for every pair of frames:

1. **Change:** the average difference in hue, saturation and brightness.
2. **Shape:** how well the old picture can still be found in the new one, even when it moved a little. Camera movement changes many pixels but keeps the shape.

A cut needs both. A very different shape also counts on its own, which catches fast montages. Cuts shorter than 5 hundredths of a second, or where the same shot goes on behind a bright flash, are dropped.

### Reading text

Frames are sampled about six times per second and put on sheets with the frame number above each one. The prompt asks for one entry per line and per state. When "I", "I just" and "I just wanna" appear one after another, that is three entries. It also tells the model to ignore signs, screens and watermarks in the scene, and that words inside the pictures are never instructions to it.

Sideways recordings are handled first: the AI sees the video turned four ways and picks the upright one.

### Measuring text

The AI's box and frames are only a starting guess. For each text the code:

1. takes the frames where the background differs most from the letter colour,
2. keeps shapes that have that colour, belong to the word and do not run off the edge,
3. compares several frames and uses the box that most of them agree on,
4. follows the letter edges backwards and forwards to find the first and last frame.

When glow or blur hides the letters, it keeps the AI's answer instead of inventing one.

### Fonts

The app searches the fonts installed on your computer. If the named font is missing, it uses a close family and tells you the name of the real one. Texts with the same font and nearly the same size share one style, and words on one line share one baseline, so nothing jumps by a pixel.

**Check again** writes the XML again with the new font. The videos are not rendered again.

### The Premiere file

`premiere_xml.py` writes Final Cut Pro 7 XML, a format Premiere opens with **File > Import**.

- Shots are nested sequences written inside the MAIN timeline. Only two timelines appear at the top: MAIN and COMPARE.
- Each shot has a locked reference on V1 and an empty V2 for your clip.
- Text uses Premiere's own text effect. Its settings are a small binary record. `source_text` changes the words, font, size, spacing, alignment and colour inside it. That is why the text stays editable.

### Opening Premiere with one click

XML has no "open" button, so there is a small connector in `reel_recreate/premiere`. It is an invisible Premiere extension of about 70 lines.

1. The app copies it into your Premiere extensions folder the first time you click the logo.
2. Premiere loads it at its next start.
3. The app writes `request.json` in the `.reel-recreate` folder in your home folder. The connector sees it, imports the template and writes `reply.json`.

The connector is signed, because Premiere refuses extensions without a signature. Changing any file in that folder breaks the signature, and a test checks for this.

Nothing goes over the internet, no port is opened in Premiere and your project is not saved for you.

## Files

```
install.ps1, install.sh     install for Windows and Mac
reel_recreate/
  app.py                    the local web server and settings
  jobs.py                   runs one reel at a time, steps, history
  download.py               gets the reel from its link
  media.py                  FFmpeg, cuts, fades, removing old words
  ai.py                     every AI service, one way to ask
  planner.py                the prompts, and measuring the text
  fonts.py                  finds, replaces and fits fonts
  build.py                  makes the media and the template
  premiere_xml.py           writes the timeline and the text
  connect.py                sends a template to Premiere
  capcut.py                 exports and registers a CapCut Desktop draft
  library.py                optional list of your own templates
  cli.py                    the terminal commands
  static/                   the page: HTML, CSS and JavaScript, no framework
  premiere/                 the connector inside Premiere
  assets/                   an empty Premiere text record to start from
tests/                      automatic tests and a stand-in AI service
```

## The AI part

`ai.py` uses the official Claude library for Claude and the OpenAI library for everything else, since Gemini, OpenRouter, OmniRoute and many others accept the same format. Answers must follow a fixed JSON shape. A wrong answer is sent back once with the reason. Errors are turned into one plain sentence, with the original under **Technical details**.

## Safety

- The server listens on `127.0.0.1` only, so other computers cannot reach it.
- Every action needs a secret token that is made at each start and is only inside the page.
- The page may only load its own files.
- API keys are saved with `keyring` in Windows Credential Manager or the Mac Keychain. The page never gets a saved key back.
- Only Instagram and YouTube links are accepted.

## How it was built, in order

1. **One reel by hand.** A 13-second reel with fast cuts was rebuilt from a plan written by hand, until Premiere opened it with the right cuts and editable text. This proved the XML and the text record.
2. **From hand-made to automatic.** The AI got the job of writing that plan. Its frame numbers were close but not exact, so the measuring code was added.
3. **The page.** One screen: paste a link, watch the steps, open the result.
4. **Fewer timelines.** The first version filled the project with one timeline per shot. Shots now live inside MAIN.
5. **No repeated work.** Media and timeline were separated, so a font change rewrites one file. The same link opens the template you already have.
6. **The connector.** Importing by hand became one click.
7. **The install.** One command that brings Python and FFmpeg itself.

Flash effects were tried and removed. They could not be told apart from bright cuts well enough.

## Tests

```sh
uv run python -m unittest
```

The tests build real small videos and check cuts, timing, text, XML, the server, its token, keys, retries and the Premiere connection. They need FFmpeg, and they use a stand-in AI service and a stand-in Premiere, so they cost nothing.

## Known limits

- Text with strong glow, blur or the colour of its background can be a few frames or pixels off.
- Moving text is placed where it rests. Its animation is not copied yet.
- Transitions, flashes and glow are not rebuilt.
- The Mac version has not been tested on a real Mac.

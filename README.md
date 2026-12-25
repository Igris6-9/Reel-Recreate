# Reel Recreate by IGR!S

Paste an Instagram or YouTube reel and get an **editable Premiere Pro template**: the same cuts, the same text at the same moments, and the original sound. Then put your own clips inside.

- Every shot is its own nested sequence with an empty track for your video.
- Every text is a real Premiere text clip. Click it and type.
- It runs on your own computer, with your own AI key.

Made by IGR!S

## What you need

| | |
| --- | --- |
| Computer | Windows 10 or 11. The Mac version is included but has not been tested yet. |
| Editor | Premiere Pro 2022 or newer |
| AI key | Claude, OpenAI (GPT), Google Gemini, OpenRouter, OmniRoute, or another service under **Others** |
| Internet | For the install, the reel download and the AI |

You do not need to install Python or FFmpeg yourself.

## 1. Install

### Way A: download the folder, then run one command

1. Click the green **Code** button at the top of this page, then **Download ZIP**.
2. Right-click the ZIP and choose **Extract All**.
3. Open the extracted folder until you see `install.ps1`.
4. Click the address bar of that window, type `powershell` and press Enter.
5. Paste this and press Enter:

```powershell
powershell -ExecutionPolicy Bypass -File install.ps1
```

On a Mac, open Terminal, type `cd ` with a space, drag the folder into the window, press Enter, then run:

```sh
sh install.sh
```

### Way B: one command, no download

Windows PowerShell:

```powershell
irm https://raw.githubusercontent.com/Igris6-9/Reel-Recreate/main/install.ps1 | iex
```

Mac Terminal:

```sh
curl -fsSL https://raw.githubusercontent.com/Igris6-9/Reel-Recreate/main/install.sh | sh
```

### What the install does

It puts [uv](https://docs.astral.sh/uv/), Python, this app and FFmpeg on your computer, for your user only. It does not ask for an admin password. When it is done, the app opens in your browser at `http://127.0.0.1:8990`. That address only works on your own computer.

You can read both scripts before you run them: [install.ps1](install.ps1) and [install.sh](install.sh).

**Next time:** open PowerShell or Terminal and type `reel-recreate`. Keep that window open while you work.

## 2. Add your API key (once)

1. Click **Add API key** at the top right.
2. Choose your service.
3. Paste your key.
4. Click **Load list** and choose a model that can read pictures.
5. Click **Save**.

| Service | Where to make a key |
| --- | --- |
| Claude | https://platform.claude.com/settings/keys |
| OpenAI (GPT) | https://platform.openai.com/api-keys |
| Google Gemini | https://aistudio.google.com/apikey |
| OpenRouter | https://openrouter.ai/keys |
| OmniRoute | On your own computer, see below |
| Others | Any service that gives you an address, a key and a model name in the OpenAI format |

A ChatGPT, Claude or Gemini chat subscription is not an API key. The key page of each service shows its own prices and free limits.

You can also do this without the browser: type `reel-recreate key`.

### OmniRoute

[OmniRoute](https://github.com/diegosouzapw/OmniRoute) is a separate free program that joins many AI services behind one key. Some of them have free limits.

1. Install Node.js 24 LTS from https://nodejs.org.
2. In a new terminal, run `npm install -g omniroute`, then `omniroute`. Keep that window open.
3. Open http://localhost:20128 and set a password.
4. Open **Providers** and connect at least one service.
5. Open **API Keys**, create a key and copy it.
6. In Reel Recreate choose **OmniRoute (free models)**, paste the key, click **Load list** and choose a model that can read pictures, for example `auto/vision` if it is in your list.

## 3. Make a template

1. Paste a reel link and click **Recreate**, or choose a video from your computer (up to 3 minutes).
2. Watch the eight steps: download, audio, cuts, text, timing, effects, texts, Premiere file.
3. Press play to check the result.

## 4. Open it in Premiere Pro

1. Open your project in Premiere Pro.
2. Click the **Premiere Pro** logo under the video.
3. **The first time only:** Premiere must be closed and opened once, so it can load the small connector. Save your work, reopen Premiere and click the logo again.

The connector is a small invisible extension that each person's own Premiere loads. It only talks to this app on the same computer.

**If the logo does not work,** click **Open folder**, then in Premiere choose **File > Import** and pick `OPEN IN PREMIERE.xml`. You get the same template.

You get two timelines:

| Timeline | What it is |
| --- | --- |
| `... - MAIN - by IGR!S` | Your editable template |
| `COMPARE - original reel - by IGR!S` | The original reel, to look at |

Then:

1. In MAIN, double-click a shot and put your clip on **V2 YOUR VIDEO**. The reference under it is locked.
2. Click any text in MAIN and type your own words.
3. Export as usual.

Keep the template folder where it is while you edit. Premiere reads the video and sound from there.

If a font is missing, the app names it and uses a similar one. Install the font and press **Check again**. Only the Premiere file is updated, so it takes a moment.

## 5. Open it in CapCut Desktop

1. Close **CapCut Desktop** if it is open (CapCut overwrites its project index on exit).
2. Click the **CapCut** logo under the video (or on any item in **Templates history**).
3. Reel Recreate creates a CapCut draft with all cuts, editable text clips, fade overlays and original audio, registers it at the top of your CapCut projects list, and opens CapCut.

If CapCut Desktop is not installed on this computer, the draft files (`draft_content.json` and `draft_meta_info.json`) are saved inside the template's `capcut` folder.

## Commands

| Command | What it does |
| --- | --- |
| `reel-recreate` | Opens the app |
| `reel-recreate key` | Saves your API key and model without the browser |
| `reel-recreate setup` | Checks FFmpeg |

Update: run the install command again. Remove: `uv tool uninstall reel-recreate`.

## Privacy

- Your API key is kept in Windows Credential Manager or the Mac Keychain. It is never written to a file and never sent to me.
- Pictures from the reel go only to the AI service you choose.
- Your templates stay in the `Reel Recreate` folder in your home folder.

## Not included yet

- Flashes, glow, transitions and text animation. Cuts, text, timing, sound and fades from or to black are included.
- After Effects and DaVinci Resolve. Their logos are shown, but only Premiere Pro and CapCut Desktop work now.

Very stylised text, or text that looks like its background, may need a small fix by hand. A stronger AI model reads text better.

## If something goes wrong

| Problem | What to do |
| --- | --- |
| `reel-recreate` is not recognised | Close the terminal and open a new one |
| The page does not open | Type `reel-recreate` in the terminal and keep it open |
| The key is not accepted | Copy the whole key again and check that your account has credit |
| The model may not read pictures | Choose another model, one with vision |
| The link does not download | The reel may be private. Choose the video file instead |
| The Premiere logo does nothing | Reopen Premiere once, or use **Open folder** and import the XML |

## How it was built

[docs/HOW-IT-WORKS.md](docs/HOW-IT-WORKS.md) explains every step, every file and every choice in this project.

To run it from the code:

```sh
uv sync
uv run reel-recreate
uv run python -m unittest
```

## License

[MIT](LICENSE). Anyone can use, change and share it. Please keep the copyright line.

## Please note

Use reels you have the right to use. Premiere Pro, After Effects, DaVinci Resolve and CapCut belong to their owners. This project is not connected to them, or to Instagram or YouTube.

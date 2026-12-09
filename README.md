# AI Media Studio

A local app (runs on your computer, opens in your browser, Khmer or English) with these tabs:

| Tab | What it does | Needs |
|---|---|---|
| **Download video** | Save videos (MP4) or audio (MP3) from YouTube, TikTok, Facebook, Instagram, X and 1000+ other sites. Several links at once, whole playlists (up to 50), subtitles (SRT), thumbnail, and private videos through your browser login | Free |
| **Text to voice** | Turn text of any length into speech with 300+ neural voices in 70+ languages, including Khmer (km-KH). Also writes a matching subtitle file (SRT) | Free |
| **Voice clone** | Clone a voice from 1-3 audio files, or **record your voice right in the page** (microphone, level meter, a text to read aloud), make it say any text, delete it when done | ElevenLabs API key |
| **AI movie** | **AI writer** turns an idea into scenes, narration, picture descriptions and the main character's look (Khmer, English and 8 more languages). Then the movie maker builds an MP4: one AI picture with camera motion (or an AI video clip) per scene, narration, burned-in subtitles plus an SRT file, transitions, background music. 16:9, 9:16 (TikTok/Reels/Shorts) or 1:1. **Redo one scene**: under the finished movie, edit a scene's text or picture description and remake just that scene, or put **your own picture or video clip** in any scene | Free (pictures) or Replicate token (video clips) |
| **Library** | Every file you made: play, save, delete, open the folder | |
| **Settings** | Optional API keys | |

Every long job has a progress bar and a **Stop** button.

## Install and start (Windows)

1. **Get the app:** on this GitHub page press **Code → Download ZIP**, then right-click the ZIP → **Extract All**.
2. **Install Python 3.10 or newer** from https://www.python.org/downloads/ — during setup tick **Add python.exe to PATH**.
3. **Start:** double-click **Start AI Media Studio.bat** in the extracted folder.
   - If ffmpeg is missing, the window installs it with winget (accept its terms), then asks you to run the file again.
   - The first start installs the Python packages (a few minutes). Then your browser opens at http://127.0.0.1:7860.
4. Use the ខ្មែរ / English switch at the top right to change the page language.

From a terminal instead: `pip install -r requirements.txt`, then `python app.py`. Needs ffmpeg with libass on the PATH (Windows: `winget install Gyan.FFmpeg`; macOS: `brew install ffmpeg`; Linux: your package manager). The *Open folder* button only works on Windows.

Each person uses their own API keys; nothing is shared between installs.

## Use on phones and other devices

1. Close the studio if it is open. Double-click **Start AI Media Studio (all devices).bat**.
2. The studio opens on this computer at **Settings**. The first time, type a password for other devices (at least 6 characters) under *Use on phones and other devices* and press **Save**. This computer never needs it; every other device does. Change it there any time (all devices are then signed out).
3. If Windows asks whether Python may use the network, tick **Private networks** and press **Allow**.
4. The black window (and Settings → *Use on phones and other devices*) shows an address such as `http://192.168.1.20:7860`. On the phone, connected to the **same Wi-Fi**, open that address in the browser and sign in. Devices stay signed in for 30 days.

This computer must stay on with the black window open. Jobs run on this computer, so a phone can start a movie and download the result.

**From anywhere (not only home Wi-Fi):** install the free **Tailscale** app (tailscale.com) on this computer and on each phone, and sign in with the same account on all of them. Then use the address that starts with `100.` from anywhere with internet. It is a private network: only your own devices can reach the studio, it is not on the public internet.

**Recording with a phone's microphone** needs an https address (browsers block the microphone on plain http). With Tailscale: in the Tailscale admin page turn on *HTTPS certificates*, then on this computer run `tailscale serve --bg 7860` and open the `https://….ts.net` address it prints. Everything else works on plain http.

Never put the studio directly on the public internet (router port forwarding): it holds your API keys and can download and delete files on this computer.

## Where files go

Everything is saved under `output/`: `downloads/` (playlists get their own folder), `voice/`, `clone/`, `movies/`. The Library tab shows them all.

## Tips

- **Redo a scene:** each scene of a finished movie has a card with its picture, text and picture description. Change them (or not) and press **Redo this scene**: only that scene gets a new picture (and new narration if you changed the text), then the movie is rebuilt and the old version replaced. Scenes can be redone for 7 days; after that their files are cleaned up.
- **Record a voice sample:** in Voice clone press **Start recording**, read the text shown (or say anything), press **Stop recording**. Record 30 seconds or more in total (several recordings add up); play them back or delete them before creating the voice. The first time, the browser asks to use the microphone: press Allow. Recordings are converted to MP3, sent to ElevenLabs, and deleted from this computer right after.
- **Your own picture or clip in a scene:** on a scene card press **Use my own picture/video**, choose a photo (JPG, PNG, WEBP) or a clip (MP4, MOV, WEBM), then **Use this file**. It takes a few seconds (no AI wait). Photos are cropped to the movie's shape and get the same slow camera motion; a clip shorter than the narration loops. The narration and subtitles stay.
- **Narrate a scene in your own voice:** on a scene card press **Record the narration with my voice**, read the scene's text, press **Stop recording**, listen to it, then **Use my narration** (or choose an MP3/M4A/WAV file with **Use my own picture/video/audio**). Silence at the start and end is cut and the volume is evened out; the scene becomes as long as your recording, the picture is kept, and the text stays as the subtitle. Takes a few seconds. The recording is deleted from the upload folder right after.
- **Same character in every scene:** fill in "Main character's look" (the AI writer does it for you). All scenes also share one picture seed.
- **Private or age-restricted videos:** choose your browser under "Use my login from". Close that browser first if it says it can't read the login.
- **Download quality:** **Best** picks the best version in H.264, which plays everywhere (phones, editors, Windows). **Highest** gets up to 4K in any format, which some players can't open.
- **Subtitles:** the original Khmer and English tracks are downloaded. If the site limits requests, the video is still saved and you see a note.
- **Khmer** works everywhere: pick `km-KH-SreymomNeural` or `km-KH-PisethNeural` for narration. Subtitles are drawn with the Khmer UI font and never split a letter cluster. Scene text in Khmer (or any language) is translated to English only for the picture AI, so the pictures match the story; narration and subtitles keep your words.
- If a site stops downloading, update the downloader: `python -m pip install -U yt-dlp` (the launcher does this each time).

## Privacy

- Story ideas go to Claude (with an Anthropic key) or to the free Pollinations text service; picture descriptions go to Pollinations or Replicate; scene text is sent to Google Translate's free web service for picture prompts; text to voice uses Microsoft Edge's online voices; cloning uploads your samples to ElevenLabs.
- `settings.json` (API keys) and `access.json` (the device password, stored only as a hash) stay on this computer. Do not share them.
- Only download videos you have the right to use, and only clone voices with the speaker's permission.

## Tests

`python -m unittest discover tests` runs 40 offline checks (text splitting, Khmer line breaks, subtitles, transitions, picture cropping, recordings and scene narration, story checks, settings, the library's delete safety, and the password for other devices).

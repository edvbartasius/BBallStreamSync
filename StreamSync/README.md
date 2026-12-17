# StreamSync

StreamSync plays the HD video from one stream and the TV3 commentary from another, kept in sync.

```
TV3 Play (browser) ──sound──▶ VB-CABLE ──▶ StreamSync delay buffer ──▶ your speakers/headset
HD stream (.m3u8) ──────────▶ mpv window (muted)
                                 ▲ StreamSync watches it: when it freezes, the audio waits too
```

TV3 is usually ahead, so StreamSync holds TV3's audio back by the gap. The delay can be anything from a few milliseconds to 5 minutes. You can change it live with hotkeys.

## One-time setup

0. **Put the `StreamSync` folder in a short path**, for example `C:\StreamSync`. In a very deep folder, Windows' path length limit breaks the audio library.
1. **Run `StreamSync.bat`.** The first run starts `setup.ps1`, which:
   - installs the Python packages
   - offers to install mpv through winget
   - checks whether VB-CABLE is installed
2. **Install VB-CABLE** (free, from <https://vb-audio.com/Cable/>):
   1. Unzip it.
   2. Right-click `VBCABLE_Setup_x64.exe` and choose **Run as administrator**, then **Install Driver**.
   3. Reboot.
3. **Send the TV3 browser's sound into the cable:**
   1. In StreamSync, pick the browser next to **Open TV3**, press **Open TV3**, and start the live channel.
   2. Go to Windows **Settings → System → Sound → Volume mixer**.
   3. Under that browser, set **Output device** to **CABLE Input**.

   Windows remembers this per browser. **Everything** that browser plays now goes through StreamSync, and is silent whenever StreamSync isn't running. So either:
   - **use a second browser only for TV3** (e.g. `winget install Mozilla.Firefox`), and your normal browser keeps working as usual, or
   - **use your normal browser** and set its output back to **Default** after the game.

   TV3 Play is copy-protected (Widevine). Brave asks to enable Widevine the first time; Firefox asks to "Enable DRM".

## Finding the video stream address (.m3u8)

1. Open the page with the iframe in Chrome and start the video.
2. Press **F12**, open the **Network** tab, and type `m3u8` in the filter box.
3. Click the request (usually `index.m3u8`, `playlist.m3u8`, `mono.m3u8` or similar).
4. Copy the **Request URL**. Paste it into **Video stream (.m3u8)** in StreamSync.
5. Look under **Request Headers** for **Referer** (and sometimes **Origin**):
   - Paste the Referer value into **Referer**.
   - Add any other required header in **Extra headers** as `Origin: https://…`. Separate several headers with ` | `.
6. If mpv says `403 Forbidden`, a header is missing, or the address has expired. These addresses often contain a token that changes every session, so expect to paste a new one before each game.

## Each game

1. Start `StreamSync.bat`.
2. Press **Open TV3** and start the live channel.
3. Paste the new `.m3u8` address and press **▶ Start video**. The player starts 10 segments behind live, so it has a cushion against freezes.
4. Press **▶ Start audio**. TV3's sound now comes out of your speakers, delayed. The delay is remembered from last time.
5. **Sync once** with the game clock, a whistle or a made shot:
   1. Press **F8** when the moment appears on the **TV3 picture**.
   2. Press **F9** when the same moment appears on the **HD video**.
   3. The gap is measured and applied.
6. **Fine-tune by ear:**
   1. Press **Ctrl+Alt+L** to listen to **Both**. Arena sounds (buzzer, whistles, crowd) will echo while the streams are out of sync.
   2. Use **Ctrl+Alt+← / →** (±0.1 s) until the echo is gone.
   3. Press **Ctrl+Alt+L** again to go back to TV3 audio only.
7. Press **Save** to store the profile.

## Hotkeys (system-wide, changeable in `config.json`)

| Key | Action |
|---|---|
| F8 / F9 | Mark the same moment on the TV3 picture / the HD video |
| Ctrl+Alt+← / → | TV3 audio 0.1 s earlier / later |
| Ctrl+Alt+↓ / ↑ | TV3 audio 1 s earlier / later |
| Ctrl+Alt+L | Listen to: TV3 → video → both |
| Ctrl+Alt+K | Follow video freezes on/off |
| Ctrl+Alt+R | Restart (reconnect) the video |

## What happens when the video freezes

With mpv and **Follow video freezes** turned on:
- **The video buffers:** the TV3 audio pauses too, then both continue together. The status line shows `FROZEN`.
- **You pause the video** (Space in mpv): the audio pauses as well. This is how you build a bigger cushion: pause for 20 s, and the video and audio stay in sync while mpv stores more video.
- **The video reconnects:** after it has been frozen for 30 s (`stall_restart_s`) or the player crashes, it reconnects. The delay is corrected from the stream's timestamps. If the source restarted its own encoder, the timestamps change. The log then says *check sync*: press F8/F9 again.
- **The source itself is down:** nothing can hide that. When it comes back, the audio continues in sync.

With **VLC** as the player, the video and delayed audio still work. VLC can't report its position, though, so after a freeze you have to re-sync with F8/F9.

## Profiles

Each profile stores:
- the TV3 page
- the video address
- the headers
- the player settings
- the last delay

Use **New / copy…** for different channels or sources. Everything is kept in `config.json`.

## Files

- `streamsync.py`: the app window
- `audio_delay.py`: the delay buffer (captures CABLE Output, plays it back later)
- `video_player.py`: starts and watches mpv or VLC
- `sync_logic.py`: makes the delay follow freezes and reconnects
- `hotkeys.py`: system-wide hotkeys
- `player.log`: the last video player output, useful when a stream won't start

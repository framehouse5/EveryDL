# EveryDL

## What it is

A simple TUI app for downloading audio and video from many sites like youtube and spotify. Made in Python using yt-dlp and Textual

## DEMO (Old, for first ship)

https://github.com/user-attachments/assets/2d1f8d21-af0f-4491-86c5-ab4a263b8f50

## DEMO (New, for second ship with new features)

https://github.com/user-attachments/assets/01737954-26da-415d-9ea6-c427945014c8

## Why I made this:

For personal use, downlaoding media, and also to learn yt-dlp. its a very intresting tool in python, i really enjoyed learning to use it, and also textual - that is also a new thing i used, its useful.

## What it does

Download youtube videos, spotify tracks, instagram, TikTok, X, SoundCloud etc and 1000+ other sites using yt-dlp. Playlists supported. Downloaded media are found in your `Downloads/EveryDL/` folder (auto made on first download)

Has a TUI made with Textual, with a progress bar, ETA and a log. And there are download controls like pause/resume, stop and skip item.

You can paste a link, type a search query instead of a link, or paste multiple items separated by `;`

You can pick format - best quality, 1080p, 720p, 480p or audio only (MP3). There are also options to embed subtitles, chapters and thumbnail.

## How it works behind the scenes

1. You paste a link / search query / multiple items separated by `;` and select a format (best, 1080p, 720p, 480p and audio MP3 where you can select audio quality too), the app first checks if it is a playlist or search.
2. If it is, you get to pick wether to download all the videos in the playlist or the latest one or select custom ones to download
3. Each video is downloaded one at a time into `Downloads/EveryDL/`
4. Since Spotify links cant be directly downloaded, the app reads the public details like track name, artist etc and searches for the best match on youtube and downloads them.
5. After a file is downloaded, ffmpeg is used to process them

## Try it

Windows: download `EveryDL.exe` from [Releases](https://github.com/framehouse5/EveryDL/releases), double-click it.

Linux: download `EveryDL-linux` from [Releases](https://github.com/framehouse5/EveryDL/releases), then:
sudo apt install ffmpeg xclip
chmod +x EveryDL-linux
./EveryDL-linux

## Shortcuts

1. Enter start download
2. Ctrl+V paste
3. Ctrl+P pause/resume
4. Ctrl+X stop
5. Ctrl+N skip current item
6. q quit

## Notes

One limitation in the app - playlists have a cap of 100 items.

AI was used but not too much and my session is there in the repo and everything is journaled. Pls check out my journal, i spent a lot of effort on that, also check out my agent sessions.


## Important Note:

My github account - stellar5055 randomly somehow got suspended from github right as i was about to ship, i dont know why, i only have like 4 repos, because of that, i contacted their support, no response in 2 days, so i decided to make another github account temporarly. you can see that i made this github account(framehouse5) today only (8-12-28), and all the commits (except like last few which were mostly migration and docs made after suspension) are made from my original stellar5055 acount. 

If any more info needed on what was the problem or more proof, pls dm me on slack (@ammarmuhammad5055)

This is just a temporary account until i can get my original account back, that is why i didnt update my github account in hackclub auth or hackatime

the original repository was github.com/Stellar5055/EveryDL - including it here just in case it gets fixed before this is reviewed.

![github-suspend](media/github-suspend.png)

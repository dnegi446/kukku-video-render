# kukku-video-render

Free video editing for the KUKKU TUNES channel, run on GitHub Actions.

Make sends a job (`repository_dispatch`, event type `render`) with the song, the
8 scene images, the lyric lines and Kie's timestamped lyrics. `render.py` makes a
1080x1920 video where each image changes exactly when its line is sung, with the
Hindi line as a caption in the Baloo 2 font and a soft fade-out at the end.
The video is published as a release and Make is called back with its link.

Story videos: send `"mode": "story"` with `audio_url` (one narration of all the lines),
`lyrics` (one story line per image), `images`, `screen_texts` and `title`. `story.py` finds
each line in the narration, sets an exact 1 second pause after a line ending in `?`, and
adds soft music (`assets/bgm/soft_lullaby.mp3`, our own tune from `tools/make_bgm.py`).
If the narration does not match the script, the job fails instead of guessing.

Test jobs: `tests/job.json` is the one that runs, `tests/song_job.json` is a song example.
Test: edit `tests/job.json` and push.

## Cover (thumbnail)

Add `cover_text` (3 to 4 short words, `|` for a new line) and optionally `cover_image` to the job. `cover.py` puts the words on the top third of the picture and the release gets `<job_id>_cover.jpg` (9:16). The callback carries it as `cover_url`, empty when there is none. A cover problem never stops the video.

# kukku-video-render

Free video editing for the KUKKU TUNES channel, run on GitHub Actions.

Make sends a job (`repository_dispatch`, event type `render`) with the song, the
8 scene images, the lyric lines and Kie's timestamped lyrics. `render.py` makes a
1080x1920 video where each image changes exactly when its line is sung, with the
Hindi line as a caption in the Baloo 2 font and a soft fade-out at the end.
The video is published as a release and Make is called back with its link.

Test: edit `tests/job.json` and push.

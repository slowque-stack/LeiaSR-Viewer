# Example files

One file for each main kind of picture, video and 3D model that LeiaSR Viewer opens. Drop one on the window, or open the first and go through the rest with `N` and `P`.

| File | What it shows |
|---|---|
| `photo_2D.jpg` | An ordinary photo. The viewer makes its depth with AI |
| `stereo_SBS.jpg` | A stereo photo, left and right view side by side, full width |
| `stereo_camera.mpo` | The same stereo photo as a 3D camera saves it |
| `depth_pair.jpg` and `depth_pair_depth.png` | A photo with its own depth map (16-bit, white = near), used instead of the AI's |
| `video_SBS.mp4` | A stereo video, side by side, 5 seconds |
| `video_360.mp4` | A 2D 360° video, 5 seconds |
| `panorama_360.jpg` | A 2D 360° panorama, equirectangular. Press `V` for the little planet and the other views |
| `panorama_360_TB.jpg` | A stereo 360° panorama, left view over right view |
| `panorama_VR180_SBS.jpg` | A stereo 180° panorama (VR180) |
| `panorama_cubemap.jpg` | A 360° panorama as the six faces of a cube |
| `panorama_cylindrical.jpg` | A 200° sweep, as a phone makes it |
| `model.glb` | A 3D model in one file |
| `model.obj` and `model.mtl` | The same 3D model as OBJ, with its colours beside it |
| `points.ply` | A point cloud of 200,000 points. `[` and `]` change the size of the points |
| `scene.splat` | A scene of 150,000 Gaussian splats, which opens with you standing inside. `I` shows it from outside |

The viewer recognises each of them by itself, from the file's contents or the words in its name, such as `SBS`, `TB`, `360` and `VR180`.

Everything here was made for this project by `docs/make_assets.py` and has the same license as the app.

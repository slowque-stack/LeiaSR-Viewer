# LeiaSR Viewer

A standalone Windows 11 app that shows photos, videos, panoramas and 3D models in glasses-free 3D on a LeiaSR lenticular monitor, such as the Samsung Odyssey 3D (G90XF). It's the standalone sibling of [ComfyUI-LeiaSR-Viewer](https://github.com/slowque-stack/ComfyUI-LeiaSR-Viewer) and uses the same eye-tracked weaving, video player and 2D+depth view synthesis. You don't need ComfyUI.

- **Stereo files** are shown as they are: side-by-side (full or half), crossed, top-bottom, `.mpo` camera photos, `.jps`, and `name_L` / `name_R` pairs.
- **2D + depth files** use their depth map: a packed `image | depth` picture, or `photo.png` next to `photo_depth.png`.
- **Ordinary 2D photos and videos** get an AI depth map from Depth Anything V2 on the GPU, through DirectML: the fast Small model, or the more detailed Large model (`D`), which the app downloads the first time you pick it. Any DirectX 12 GPU works, and you don't need to install CUDA. Videos are converted live while they play.
- **3D models** (GLB, glTF, OBJ, FBX, STL and PLY, with point clouds, and Gaussian splats in PLY, SPLAT, KSPLAT and SPZ) stand in the screen as real 3D objects: turn them with the mouse or a finger, and move your head to look around them. Or stand inside a scene and walk through it.
- **Panoramas**, 360° and VR180 pictures and videos, in 2D or stereo: look around in them in 3D, or see them as a little planet, a tunnel or a flat map. Equirectangular, cubemap, EAC, pyramid, barrel, cylindrical and rectilinear sources all work (see [Panoramas](#panoramas)).
- **Layers**: several files or links open and playing at once, over each other, each as big, as see-through and where you like (see [Layers](#layers)).
- **Plugins** process what you see, in 2D and 3D: upscaling, sharpening, cutting out the subject, or anything you add (see [Plugins](#plugins)).
- **Copy and paste**: copy the file and its picture, or the two 3D views side by side, and paste pictures, files or file paths in to view them.
- **Slideshows** of a folder, and **saving or batch converting** pictures and videos from any of these formats to another: side-by-side, top-bottom, crossed, anaglyph, image | depth, MPO, JPS, L/R files or 2D.

![A 2D picture and the depth map the viewer generates for it](docs/images/ai_depth.png)

*A plain 2D picture (left) and the depth map LeiaSR Viewer makes for it with Depth Anything V2 Small (right, white = near). The viewer uses the depth map to build a left and a right eye view, and the monitor weaves them into glasses-free 3D.*

## Screenshots

![The viewer window on a Samsung Odyssey 3D showing the sample picture in 3D, with the touch toolbar at the top and the bar with the player buttons at the bottom](docs/images/viewer_window.png)

*The same picture in the viewer window on a Samsung Odyssey 3D (G90XF), captured from the screen, with the touch toolbar shown. A screen capture records the interlaced image sent to the lenticular lens, not the 3D effect, so the picture looks doubled here. The floor near the horizon has little disparity and stays sharp, while the spheres show double edges. The toolbar is an ordinary 2D window on top, so it stays sharp.*

![3x close-up of the interlaced eye views at the edge of the blue sphere](docs/images/weave_detail.png)

*3× close-up at the edge of the blue sphere: the two eye views are woven together in fine slanted stripes that follow the lens and your tracked eye position.*

![The help screen listing the keys](docs/images/help_screen.png)

*The start screen (`F1`). It has no disparity, so it looks sharp on the 3D monitor too.*

## Download

**[Download LeiaSR-Viewer-portable.zip](https://github.com/slowque-stack/LeiaSR-Viewer/releases/latest/download/LeiaSR-Viewer-portable.zip)** (about 257 MB, includes the Small depth model; the Large one is downloaded when you pick it). Release notes and older versions are on the [Releases page](https://github.com/slowque-stack/LeiaSR-Viewer/releases).

## Requirements

- Windows 10/11 x64 with a DirectX 12 GPU.
- The LeiaSR platform software for your 3D monitor, with the *Simulated Reality Service* running. The app looks for it in `C:\Program Files\LeiaSR\Platform\bin`. Set `LEIASR_BIN` if it's installed somewhere else.

## Use

Unzip the [downloaded](#download) `LeiaSR-Viewer-portable.zip` anywhere and run **LeiaSR Viewer.exe**. To open a file, drop it (or a folder) on the window, press **O**, paste it with **Ctrl+V**, open a link, a camera, a live stream or a scanner with **Ctrl+U**, pick it from the **History** (`Ctrl+H`) or the **Play list** (`Ctrl+L`), or start the app with the file (`"LeiaSR Viewer.exe" photo.jpg`, or *Open with* in Explorer). `"LeiaSR Viewer.exe" --slideshow D:\3D` starts a slideshow of a folder, and `"LeiaSR Viewer.exe" "camera:My Webcam"` or `"LeiaSR Viewer.exe" rtsp://…` starts with a camera or a stream.

**Help.** Press **Help** on the toolbar, or `Ctrl+F1`, for the full help: every feature, key and button, with contents, an A–Z index and a search box. It opens in your web browser and works without the internet. It is the file `help\index.html` beside the program ([docs/help.html](docs/help.html) here; `docs\make_help.py` fills in its toolbar table and checks it).

**Example files.** The [assets](assets) folder holds one example of each main kind of file: 2D, stereo and depth photos, videos, panoramas, 3D models, a point cloud and Gaussian splats.

**The hourglass.** While the viewer fetches a link, buffers a stream or works out the 3D, an hourglass takes the place of the mouse pointer on the picture, with a line saying what it is doing. Without a pointer there, such as on a touch screen, it is in the middle of the picture. During work in the background (**Save as**, downloading a depth model) the pointer stays, and the hourglass is beside it while the mouse moves.

**Without a keyboard** (Windows tablets, touch screens), use the toolbar. Tap the picture to show it, or tap again to hide it. At first it shows only the buttons used most while watching: **Link / live**, the **AI** depth model, **Light**, **Plugins**, **Undo**, **Redo**, **Clear**, **Copy**, **Paste**, **Save as**, **Help**, and **All buttons**, which brings every other command below as a button with an icon and a label (**Fewer** goes back; your choice is kept). Under the picture, a bar comes and goes with the toolbar, and also by itself when the mouse is at the bottom edge. It shows the address of what is on screen, the link or the file's path. Copy it, type or paste another link or path there (right-click for Cut, Copy, Paste), and press **Open link** or Enter. With the box empty, **Open link** lets you pick a file instead. It is the same box as the one in **Link / live**: change one and the other follows. Above it are the player's buttons: previous file, 10 seconds back, play or pause, 10 seconds ahead and next file. For a picture, play starts a slideshow of its folder. For videos, a timeline shows where you are; drag or click it to jump. Beside it, the viewer's own volume: drag the slider or turn the mouse wheel over it, and click the speaker to mute. It sets only the viewer's sound, not Windows' volume, and is kept for next time. After it, **3D** or **2D** says how the picture is shown; press it (or `3`) to switch. Then come **Zoom zone** (`Z`), and the camera button (or `F12`) copies a snapshot of the frame on screen to the clipboard as a picture, at its own size and shape: the picture of a 2D file, the left view of a stereo one. The next one switches full screen on and off, and the magnifying glass opens **AI search** while its plugin is on. The crossed-out eye hides the controls (the toolbar and the navigation tools) so that only the picture is left: they stay away, whatever the mouse does and also when you tap the picture, until you press that button again (now an open eye) or `T`. Meanwhile this bar still comes when the mouse is at the bottom edge or you tap the picture, so the button is in reach. The last button quits the viewer, after asking. A narrow window leaves out what doesn't fit; **All buttons** on the toolbar then has those buttons. Esc, or a click on the picture, gives the keys back to the viewer. Only the bar answers the mouse: the toolbar doesn't come when the mouse is at an edge. The line under the buttons shows the file, layout and current settings, which is handy in fullscreen where the title bar is hidden. Hold `3D ±`, `Focus ±` or `Conv` to keep stepping. The toolbar hides itself after 5 seconds unless you tap **Pin**. Double-tapping the picture still switches fullscreen. Buttons that don't apply are dimmed, for example the ±10 s buttons while a picture is shown, or 3D strength and focus for stereo files.

To find out what a button does, rest the mouse on it, or touch and hold it with a finger, in the toolbar as well as in the bar under the picture. A bubble explains the button and names its keyboard key. On a dimmed button, the bubble also says why it is dimmed. Touching and holding a button only shows its bubble and does not run the button, except for the stepping buttons, which keep stepping while the bubble is shown.

![The touch toolbar: file, slideshow, view, 3D and app buttons, with a status line underneath. The mouse rests on Save as, and its help bubble says what the button does and that its key is E](docs/images/toolbar.png)

| Key | |
|---|---|
| `T` | Show / hide the toolbar |
| `O` | Open a file |
| `Ctrl+U` | Link or live: a picture or video from a link, a live stream, a camera, or a scan |
| `Ctrl+H` | History: reopen a recent file, or clear the list |
| `Ctrl+L` | Play list: show / hide its window |
| `F7` | Layers: show / hide their window |
| `Tab` | Pick the next layer |
| `Insert` | Add the file on screen to the play list |
| `N` / `P`, mouse wheel | Next / previous file in the folder, or in the play list while it plays (for 3D models, panoramas and zoomed-in pictures the wheel zooms) |
| `F5` | Slideshow of the folder: start / stop. `+` / `-` change the seconds per picture; `Space` pauses. Videos play through once. `Esc` ends the slideshow |
| `E` | Save the file on screen in another 3D format |
| `Ctrl+S` | Save the scene: all layers, or a 3D file for other programs (see [Scenes](#scenes)) |
| `B` | Batch convert: many files or folders at once |
| `R` | Record what you see, in 3D, to a video file or a live stream; `R` again stops |
| `Ctrl+Z`, `Ctrl+Y` | Undo, redo a change to a layer, the ground or the light |
| `Ctrl+N` | Clear: close everything and start with a blank canvas, after asking (`Ctrl+Z` brings it back) |
| `Ctrl+C` | Copy: pick the file and its picture, or the picture in a 3D format (side by side, top-bottom, anaglyph, …) |
| `Ctrl+V` | Paste: open a copied picture, file, folder or file path |
| `Z` | Zoom zone: drag a rectangle around what should fill the window (see below) |
| `+` / `-`, `Ctrl`+wheel | Zoom. `Home` shows the whole picture again (videos: **Reset view**) |
| `F11`, double-click | Fullscreen ↔ window (3D works in both) |
| `A` | Always on top of other windows: on / off |
| `L` | Layout: Auto → 2D→3D (AI depth) → SBS → SBS crossed → top-bottom → bottom-top → image\|depth |
| `H` | Format: Auto → Half (each view squeezed to half width / height, e.g. HSBS) → Full. Kept for the next files |
| `S` | Swap eyes |
| `←` / `→` | Convergence (`Shift` ×5), `0` resets it |
| `↑` / `↓` | 3D strength for depth-based views (`Shift` ×10) |
| `PgUp` / `PgDn` | Depth focus: which depth sits on the screen plane |
| `D` | AI depth model: Small → Large (downloaded once) → Apple Depth Pro 2, when installed (see below). Kept for next time |
| `G` | 3D scene with Apple SHARP for 2D photos: on / off (see below). Kept for next time |
| `K` | Head-tracked look-around in a SHARP scene or around a 3D model: on / off |
| `F` | Fit: contain / cover / stretch |
| `3` | 2D / 3D: show the picture flat, or in 3D again |
| `F12` | Snapshot: the frame on screen to the clipboard |
| `Space`, `,` `.`, `[` `]`, `Home`, `M` | Video: pause, step frame, ±10 s, restart, mute |
| Drag, right-drag, wheel, `Space`, `Home`, `X`, `C`, `Z`, `U`, `I`, `G`, `L` | 3D models: turn, move, zoom, turntable, reset the view, navigation tools, go to a place, zoom to a zone, up axis, inside / outside, ground, light (see [3D models](#3d-models)) |
| `Space`, `Shift+Space`, `,` `.`, `[` `]` | Animated 3D models: play / pause, turntable, a frame back / on, previous / next animation |
| `V`, `Y`, and drag, wheel, `Home`, `X`, `Z` | Panoramas: the next view, the source format, and look around, zoom, reset, navigation tools, zoom to a zone (see [Panoramas](#panoramas)) |
| `F1` | The list of keys on the screen |
| `Ctrl+F1` | The full help, in the web browser |
| `Esc` | Quit, after asking (ends a slideshow first). The window's X and `Alt+F4` ask too |

The title bar shows the file, the detected layout and the current settings. Auto detection uses the file name first (`SBS`, `HSBS`, `TB`, `OU`, `RL`, `crossed`, `RGBD`, …), then the picture itself: it compares the two halves, and a 16:9 frame holding two views is treated as half-width. If it guesses wrong, press `L` for the layout and `H` for half or full size; the title bar shows `Half` or `Full`, with `(auto)` while it is detected.

**Zoom.** Press `Z`, or **Zoom zone** in the bottom bar, and drag a rectangle: that part fills the window. It works for every picture and video, 2D or 3D, as well as for cameras, streams, SHARP scenes, panoramas and 3D models. Once zoomed in, drag to see another part and turn the wheel to zoom further or back out. `Home` (pictures) or **Reset view** shows the whole picture again, and so does opening another file. The depth on the screen stays comfortable however far you zoom: the two views are not pulled apart with the picture. The snapshot, **Copy** in a 3D format and **Record** take the part you see; **Save as** takes the whole picture.

**AI depth model.** Press `D`, or **AI Small** on the toolbar, to switch between the two Depth Anything V2 models. **Small** (99 MB) comes with the app and is fast enough for live video. **Large** gives finer, more detailed depth, especially on edges and small objects, but is several times slower, so 2D videos may not play smoothly. Large is not in the zip. When you pick it, the app first looks for `depth_anything_v2_large.onnx` in its `models` folder (next to `LeiaSR Viewer.exe`) and uses it if it is there. Otherwise it asks, then downloads it (about 1.3 GB, from Hugging Face) into that `models` folder. The toolbar button shows the progress; press it again to stop, and the download resumes next time. The Large model is licensed CC BY-NC 4.0, for non-commercial use only. The batch converter and `--convert` use the model you picked in the viewer (or `--model small|large`).

**Apple Depth Pro 2.** When [Depth Pro 2](https://github.com/apple-aiml-research/ml-depth-pro-2) is installed, its models follow Small and Large on `D` (for example **Depth Pro 2 Huge+**, shown as **AI Pro 2 Huge+** on the toolbar). It gives sharp, detailed depth with clean edges, and for videos it looks at the frames before each one, so the depth stays steady over time. It needs an NVIDIA GPU with PyTorch, and it isn't bundled: like SHARP (below), the viewer runs it in Stereo3D Studio's Python, with Stereo3D Studio's Depth Pro 2 code and the `depthpro2-*.pt` checkpoints you downloaded there. Otherwise, add this to `settings.json`:

```json
"depth_pro": {"python": "C:\\path\\to\\python.exe",
              "code": "C:\\folder\\that\\holds\\depth_pro_2",
              "checkpoints": ["C:\\path\\to\\depthpro2-h-eivtm5w7m5.pt"]}
```

The model loads once per session, in about 13 s for Huge+. Then a photo takes about 0.3 s and a video frame about 0.1 s on an RTX 3090, so 2D videos play at about 10 frames per second. `--convert --model depthpro2-h` uses it too. Apple licenses the Depth Pro 2 models for research use only.

**3D scene (Apple SHARP).** Press `G`, or **3D scene** on the toolbar, and 2D photos become a real 3D scene instead of a picture with a depth map. [Apple SHARP](https://github.com/apple/ml-sharp) turns the photo into about a million 3D Gaussian splats, and the viewer draws each eye's view from where the monitor's eye tracker sees that eye. The screen becomes a window into the scene: move your head and you look around the objects in it, and edges don't stretch the way they do with a depth map. SHARP only knows what the photo shows, so this works for head-sized moves; lean far to one side and the hidden sides of things show as holes and smears. `K` turns the look-around off: the scene stays put, and the two eyes still see it in 3D. `↑` / `↓` set the 3D strength and `PgUp` / `PgDn` which depth sits on the screen plane, as for depth maps; convergence doesn't apply. With Apple Depth Pro 2 picked as the depth model (`D`, see above), the scene takes Depth Pro 2's depth: SHARP was trained to bend its own depth to a given depth map, so Depth Pro 2's map is fitted to SHARP's scale and fed to it, and the splats follow Depth Pro 2's shapes and edges while the scene keeps SHARP's size. That adds about 0.3 s to a new scene; the title bar shows `Apple SHARP + Depth Pro 2 …`. Scenes made each way are kept apart, so switching back and forth is instant.

SHARP is not bundled. It needs PyTorch with an NVIDIA GPU (CUDA), Apple's SHARP code and the model file `sharp_2572gikvuh.pt` (2.8 GB). If Stereo3D Studio is installed (in `C:\Apps\Stereo3DStudio`, `Program Files` or `%LOCALAPPDATA%\Programs`), the viewer uses its Python, SHARP code and model. Otherwise, add this to `settings.json` (`code` can be left empty when SHARP is pip-installed in that Python):

```json
"sharp": {"python": "C:\\path\\to\\python.exe",
          "code": "C:\\folder\\that\\holds\\the\\sharp\\package",
          "checkpoint": "C:\\path\\to\\sharp_2572gikvuh.pt"}
```

The viewer runs SHARP in that Python as a helper process, so the model loads once per session (about 12 s). Each photo then takes about 2 s on an RTX 3090 the first time. Its scene is kept in `%APPDATA%\LeiaSR Viewer\scenes` (the last 30), so it opens at once next time. Drawing a million splats twice per frame needs a fast GPU: when the viewer starts with SHARP scenes turned on (`G`) and the 3D monitor is connected to the integrated (Intel) GPU of a PC that also has an NVIDIA card, it asks NVIDIA's driver to run its OpenGL on the NVIDIA card. Otherwise it stays on the GPU the monitor is connected to, because bringing every frame over from the other card takes longer than drawing pictures, videos and most models: after turning scenes on or off, restart the viewer to change cards. `"opengl_gpu": "default"` in `settings.json` never uses the NVIDIA card, and `"nvidia"` always does. Eye views are drawn at half the panel size and scaled up; `"scene_scale": 1.0` is sharper but slower. Saving, copying and recording still use the AI depth views. Apple licenses the SHARP model for research use only.

### 3D models

Open a `.glb`, `.gltf`, `.obj`, `.fbx`, `.stl`, `.ply`, `.splat`, `.ksplat` or `.spz` file like any picture. Each eye's view is drawn from where the monitor's eye tracker sees that eye, so the model stands in the screen as a solid object, partly in front of it and partly behind, and moving your head looks around it. Unlike a SHARP scene, a model has all its sides.

| | |
|---|---|
| Drag, or one finger; `←` / `→` (`Shift`: 45°) | Turn it: around its middle, or once you are zoomed in, around the place you grabbed |
| Right-drag, middle-drag or `Shift`+drag | Move it: the place you grabbed stays under the mouse |
| `W` `A` `S` `D`, `E` / `Q` while a mouse button is down | Go ahead, left, back, right, up and down (see Steering below) |
| Mouse wheel, `+` / `-`, or **Zoom −** / **Zoom +** on the toolbar | Zoom. The wheel zooms to what is under the mouse, the keys and buttons to the middle. Far enough in, you go through what is in front |
| `Space`, or **Turn** on the toolbar | Turntable: it turns round slowly by itself |
| `Home`, or **Reset view** | Show the whole model again |
| `X`, or **Navigation** on the toolbar | Show / hide the navigation tools beside the model (below) |
| `C`, or **Go to** beside the model or on the toolbar | Point at a place and click to go there; a line in 3D shows the way (below) |
| `Z`, or **Zoom zone** beside the model | Zoom to a zone: drag a rectangle around what should fill the window |
| `U`, or **Up** | Which axis points up: Y, Z, −Y or −Z, for a model that lies on its side or stands on its head |
| `G`, or **Ground** | The ground all models share: standing on it, at their files' places, or none (below) |
| `L`, or **Light** | The Light window: the light, and shadows (below) |
| `Shift+L` | A lamp where you look, also inside a model |
| `Ctrl`+drag | Move the light; with `Ctrl`+wheel, a lamp goes nearer or deeper |
| `I`, or **Inside / Outside** | Stand inside the model and look around, or see it from outside |
| `[` / `]` | Point clouds: smaller / bigger points |
| `↑` / `↓`, `PgUp` / `PgDn`, `K`, `3`, `S` | 3D strength, which depth sits on the screen, look-around, 2D / 3D, swap eyes, as for depth maps |

**Steering.** One drag can do everything. Keep the mouse button down and:

- hold `Shift`, or the right button too, to move, and `Ctrl`, or the middle button too, to zoom (drag up to come closer). Let go of it and you turn again.
- hold `W` `A` `S` `D` or the arrow keys to go ahead, left, back and right, and `E` / `Q` (also `R` / `F`, `PgUp` / `PgDn`) to go up and down. `Shift` is four times as fast, `Ctrl` four times as slow, and the wheel sets the speed. Inside a scene you walk level with the floor, whichever way you look. Without a mouse button down these keys do what they always do.
- hold `Alt` to turn in steps of 45°.
- press `Esc` to take the whole drag back.

From outside, a ring shows the place the model turns around or that you hold, faintly when something is in front of it. If you grab the background, that is the middle. Zooming out until all of the model is in view brings it back to the middle. This follows [Mouselook Navigation](https://github.com/dairin0d/mouselook-navigation), an add-on for Blender by dairin0d and moth3r; its code isn't used.

**Ground and origin.** All 3D models share one ground plane and one origin, drawn as faint lines with the two axes through the origin in colour. `G` steps through three ways, and the viewer remembers the one you picked:

- **Ground**: every model stands on the ground, made the same size, the first at the origin and those in other layers beside it.
- **File places**: every model is where its file has it, all at one scale, with the files' 0 at the origin. Use it for parts of one scene saved as separate files.
- **No ground**: each model is by itself, with its own view.

Models on the ground are turned, moved and zoomed together and share their 3D settings. Drag a model's tab, or `Alt`+drag the model, to slide it over the ground; each can also be lifted, turned and sized by itself, see [Layers](#layers). Models hide what stands behind them whichever layer is on top, except Gaussian splats and see-through layers. From inside a model there is no ground.

**Light and shadows.** One light shines on all 3D models. As a sun, it stays with the ground when you turn the scene. Models throw soft shadows on the ground, on each other and on themselves, softer the further they fall. Hold `Ctrl` and drag to move the light: left or right for its direction, up or down for its height. **Light** (`L`) opens a window with Direction, Height, Brightness, Warmth, Soft shadows, Light around (the even light from all sides) and a tick box for the shadows; the viewer remembers them. Both eyes get the same shadows, so they sit at the right depth. Gaussian splats, unlit models, photos and videos have their light in their colours already and aren't changed by it. Splats, glass and layers fainter than 50% throw no shadow. Without a ground, or from inside a model, the sun stays fixed to your view, without shadows.

**Lamp.** `Shift+L`, or **Lamp** in the Light window, makes the light a lamp at the place you look at, also inside a room or another model, with shadows to all sides. Drag its yellow sign, or hold `Ctrl` and drag, to move it; the wheel on the sign, or `Ctrl`+wheel, brings it nearer or puts it deeper. **Distance** and **Reach** in the Light window do that and set how far it shines, and **Put it here** brings it back to where you look. The sign isn't in copies, recordings or saved pictures. Scenes keep the lamp, and a GLB gets it as a point light.

**Navigation tools.** At the right edge of the picture, for the mouse and for touch:

- **The X Y Z ball** shows how the model is turned, with the axes of its file. Drag it to turn the model. Tap X, Y, Z or one of the small dots opposite them to see the model from that side; tap again for the other side. Inside a scene, a tap looks that way.
- **The ring** around it leans the view left or right, for a scan that isn't level. It catches at level and at every quarter turn.
- **Move** and **Zoom**: hold and drag. Drag **Zoom** up to come closer.
- **Zoom zone** (`Z`): drag a rectangle on the picture and that part fills the window. The model then turns around it; inside a scene, you turn and walk towards it. `Esc` or another tap leaves it.
- **Go to** (`C`): point at a place in the model. A dashed line in 3D runs to it, with a ring that lies on the surface there. Click, or tap with a finger, and you glide there, looking the same way and at the same zoom. From outside, that place comes to the middle and the model then turns around it. Inside a scene the line starts at your feet: click on the floor to walk there with your eyes as high as before, or on a wall or a thing to walk up to it. Go to stays on for the next click, and dragging still turns the view. `Esc`, `C` or another tap on the button ends it. The line isn't in copies, recordings or saved pictures.
- **Reset** goes back to the view the model opened with.

They fade away after 5 seconds without use, and come back when you move the mouse or touch the picture. With the toolbar pinned they stay.

![A 3D model of four balls and a block on a checkered board. At the right edge are the navigation tools: the ball with the X, Y and Z axes inside its ring, and the buttons Move, Zoom, Zoom zone and Reset](docs/images/navigation_ball.png)

*A 3D model with the navigation tools beside it. The model's edges look doubled because the capture holds both eyes' views; the tools are flat and stay sharp.*

Since the wheel zooms, go through a folder of models with `N` / `P`. At a 3D strength of about 5.5 % the depth is life-size on a 27" monitor seen from 60 cm; the usual 3 % is easier on the eyes.

**Inside a scene.** Splat scenes made from a photo or a panorama, and PLY meshes made from a panorama, open upright with you standing where the camera was, because from outside they are only a shell. Drag to look around, turn the wheel to walk towards what is under the mouse and back, or hold `W` `A` `S` `D` while you drag to walk, and drag with the right button to step sideways, up and down. `Space` looks around slowly, and `Home` brings you back to the start. The depth follows what is in front of you: 3D strength is spread between the near and the far things in view. `I` switches between inside and outside for any model, such as a room or a car's interior. Walk far from where the camera stood and you see holes and smears, since the scene has nothing there.

What is shown:

- **GLB / glTF 2.0**: colours, textures, normal maps, metal and roughness, glow, cut-out and see-through materials. **Animations play** like FBX ones (below): characters with a skeleton and objects that move, turn or grow. Shape changes (morph targets) aren't played. Files compressed with Draco or Meshopt can't be read yet, and KTX2 textures aren't shown.
- **OBJ**: with its `.mtl` file and textures, or vertex colours.
- **FBX**: binary and text, versions 6 and 7, with colours, textures (also those packed in the file), vertex colours and the file's own up axis and units. **Animations play**: characters with a skeleton and objects that move, turn or grow, looping, from the moment the file opens. `Space` (or **Play** in the bottom bar) pauses and plays, `Shift+Space` turns the model round instead, `,` and `.` step a frame, and `[` `]` go to the previous or next animation when the file holds several. The **Layers** window (`F7`) has the same controls, with a time slider to go to any moment. An animation that doesn't end where it starts goes smoothly back to its start in its last 0.3 s, so it loops without a jump. The model is sized so that it fits however it moves, and the graphics card bends it, so even big characters play smoothly. **Save scene** saves the pose on screen. NURBS and blend shapes aren't shown.
- **STL**: text and binary, with Z up.
- **PLY**: meshes and point clouds, with their colours or texture.
- **Gaussian splats** in PLY files, as 3D Gaussian Splatting and most tools since write them, and in the smaller SPLAT, KSPLAT, SPZ (versions 1 to 4) and compressed PLY (SuperSplat) files: real splats, with the colours that change with the direction you look from. They are sorted again as you turn, so near ones always cover far ones. A scene of 10 million splats takes about 7 s to open and 2.5 GB of memory while it does. A capture of a thing opens with that thing filling the screen and its surroundings behind it.

Textures and other files that a model names are read only from the model's own folder and the folders in it, so keep them together. Parts that can't be shown are named in the title bar.

**Save as**, **Copy**, the snapshot and **Record** work for models too, in every format: they take the view as you turned it, seen from straight in front, up to 3840 × 2160 for each eye. *Image | depth* gets the model's real depth, not an AI guess. The batch converter is for pictures and videos only. The views on screen are drawn at half the panel size and scaled up; `"model_scale": 1.0` in `settings.json` is sharper but needs a faster GPU.

### Panoramas

Open a panorama like any picture or video. You stand in the middle of it and look around, in 3D: stereo panoramas show each eye its own view, and 2D ones get an AI depth map that also fits where the picture's two ends meet.

| | |
|---|---|
| Drag, or one finger; `←` / `→` (`Shift`: 45°) | Look around. In the planet and tunnel views, turn it round |
| Mouse wheel, `+` / `-` | Zoom |
| `V`, or the view button on the toolbar or under the ball | The next view (below) |
| `Y`, or **Panorama** | Pick the source format, when it was not recognised or guessed wrong. The choice is kept for that file |
| `Z`, or **Zoom zone** | Drag a rectangle around what should fill the window |
| `Space`, or **Turn** | Pictures: look round slowly by itself |
| `Home`, or **Reset view** | Pictures: back to the start |
| `[` / `]` | Cylindrical and rectilinear pictures: narrower / wider, when the file doesn't say how many degrees it spans |

For videos, `Space`, `Home`, `[` and `]` keep their usual jobs; **Reset** beside the picture puts the view back. The [navigation tools](#3d-models) (`X`) work here too. Their ball is marked F, B, L, R, U and D: tap one to look to the front, back, left, right, up or down.

**Views:**

- **Normal** (rectilinear): as a camera sees it, with straight lines kept straight, up to 120° wide.
- **Wide** (cylindrical): up to the full 360° side by side.
- **Little planet** (stereographic): looking down, with the ground as a small globe and the sky around it.
- **Tunnel**: the same looking up, with the sky in the middle and the ground around it.
- **Whole map**: the panorama laid out flat.

![A 360° panorama of a village square as a little planet: the paved square and lawns form a small globe, with trees and coloured houses standing out from it all round and the sky behind. The ball at the right is marked F, B, L, R and D, and the button under it says Planet](docs/images/little_planet.png)

*A 2D panorama as a little planet, with the navigation tools. It is shown flat here (`3`), so the capture isn't doubled; on the monitor it has depth.*

**Source formats:**

| Format | What it is | Found by itself |
|---|---|---|
| Equirectangular 360° | One 2:1 picture of the whole sphere; stereo as top-bottom or side-by-side | From the notes cameras and stitchers write in the file, from names with `360`, `equirectangular`, …, or from the picture itself |
| Equirectangular 180° (VR180) | The front half, usually side-by-side | From the file's notes, or `VR180` in the name |
| VR180 (YouTube) | The same on YouTube, with more of the picture given to what is in front | From YouTube's notes |
| Cubemap | Six square faces in one picture (3×2, 6×1, 1×6, or a cross), or six files such as `sky_px`, `sky_nx`, … or `sky_right`, `sky_left`, … | From `cubemap` in the name, or the six files |
| EAC | The equi-angular cubemap YouTube uses | From YouTube's notes, or `EAC` in the name |
| Pyramid | The truncated square pyramid: a sharp front, smaller sides | From `pyramid` or `TSP` in the name |
| Barrel | Facebook's later format: a cylinder with two round caps | From `barrel` in the name |
| Cylindrical | Sweeps and landscapes that go part of the way round | From the file's notes, `panorama` in the name of a wide picture, or a phone's long sweep |
| Rectilinear | An ordinary flat photo, to look around in | Pick it with `Y` |

The name counts only when the picture's shape fits, so a holiday photo called `pyramid.jpg` stays a photo. If an ordinary picture does open as a panorama, choose **Not a panorama** in the `Y` menu.

Good to know:

- The planet and tunnel views of a stereo panorama are flat, because its two eyes only match when you look towards the horizon. 2D panoramas have depth in every view.
- **Copy**, the snapshot, **Record**, and **Save as** for pictures take the view as you see it. **Save as** for a video converts the whole panorama, not the view, and can't make 3D files from 2D cubemap, EAC, pyramid or barrel videos: record those with `R`.
- The batch converter treats panoramas as ordinary pictures.
- A file that doesn't say how wide its cylinder or photo is gets a guess, which `[` and `]` correct.

**History** (`Ctrl+H`, or **History** on the toolbar) lists the files you opened lately, newest first, with the current one ticked. Opening, dropping or pasting a file adds it. Moving through a folder with Next / Previous or a slideshow updates that entry instead of adding every file, so the list shows where you left each folder. **Clear history** at the end of the list empties it.

**On top** (`A`) keeps the viewer above other windows, for example to watch a video while you work in another program.

Settings (fit, convergence, swap, 3D strength, focus, fullscreen, always on top, last folder, history, play list, recent links, last camera, recording format, folder and stream addresses, slideshow seconds, export and batch choices) are kept in `%APPDATA%\LeiaSR Viewer\settings.json`. If something goes wrong, `%APPDATA%\LeiaSR Viewer\viewer.log` has the details.

## Links, cameras, streams and scanners

**Ctrl+U** (or **Link / live** on the toolbar) opens one dialog for everything that is not a file on this PC:

- **A link to a file.** It shows the picture or video the link points to. The link must lead to the file itself, such as `https://example.com/photo.jpg` or `…/clip.mp4`: in a browser, right-click the picture and choose *Copy image address*. Other web pages do not work, and the viewer says so. The title bar shows the download's progress. Downloads are kept in `%TEMP%\LeiaSR Viewer\Downloads` for a day, so opening the same link again is instant; press **E** to keep one for good.
- **A YouTube video.** Paste the video's page link (`youtube.com/watch?v=…`, `youtu.be/…` or a Short). The viewer streams it straight from YouTube, up to 1080p, with sound and seeking, and the title bar shows the video's title. A 3D video whose title says its layout (for example *3D SBS*) is shown that way; a 2D one gets its 3D from AI depth. 360° and VR180 videos open as [panoramas](#panoramas) by themselves, in 2D or stereo, at up to 1440p because you see only a part of them at a time. A live broadcast plays live. Age-restricted, private and members-only videos do not play, since they need you signed in on YouTube. This uses [yt-dlp](https://github.com/yt-dlp/yt-dlp); when YouTube changes its site, an update of the viewer may be needed.
- **A live stream.** `rtsp://` (IP cameras), `rtmp://`, `srt://`, `udp://`, `tcp://`, or an `http(s)://` link to an HLS stream (`.m3u8`) or an MJPEG camera. It plays live, always showing the newest picture so the delay stays short. If the stream drops, the viewer reconnects by itself and says so in the title bar.
- **A camera.** Pick it and press **Show camera**. A 3D camera that sends both views side by side is detected; a normal webcam gets its 3D from AI depth, frame by frame. Press `L` to choose the layout yourself, as for files.
- **A scanner.** **Scan…** opens Windows' own scan dialog (pick the scanner, preview, scan). The scanned picture opens like a file, in 3D from AI depth; scans are kept in `%TEMP%\LeiaSR Viewer\Scans` for a day, so press **E** to keep one.

If a link is on the clipboard, the box is already filled in; **Paste** fills it in too, and **Keyboard** brings up the touch keyboard. Pasting a link with **Ctrl+V** opens it straight away. The box remembers your last links. Live sources show `LIVE` and the time watched in the title bar; `Space` freezes the picture. Live sound is not played.

## From the browser

Send a picture, video or stream from a web page to the viewer without copying links.

**Chrome, Edge, Brave and other Chromium browsers: the extension.** It comes in the `browser\chrome-extension` folder next to `LeiaSR Viewer.exe`. [browser\INSTALL.md](browser/INSTALL.md) walks through installing it step by step, with fixes for common problems.

1. Run LeiaSR Viewer once. Each start tells Windows that it opens `leiasr://` links, so moving the folder is fine.
2. Open `chrome://extensions` (Edge: `edge://extensions`), turn on **Developer mode**, click **Load unpacked** and pick the `browser\chrome-extension` folder.
3. On a web page, right-click a picture, a video or a link and choose **Open in LeiaSR Viewer**, or **Add to the LeiaSR Viewer play list**. The extension's toolbar button sends the page's video, or its biggest picture. On YouTube it sends the video you are watching.

![A web page in Microsoft Edge, right-clicked on a picture: the menu's Open in LeiaSR Viewer entry is open, offering Open in LeiaSR Viewer and Add to the LeiaSR Viewer play list](docs/images/browser_extension.png)

*Right-click a picture: **Open in LeiaSR Viewer** shows it in 3D, **Add to the LeiaSR Viewer play list** keeps it for later (Microsoft Edge; Chrome looks the same).*

The first time on each site the browser asks whether to open LeiaSR Viewer; tick **Always allow** and choose **Open**.

![The browser's prompt: This site is trying to open LeiaSR Viewer.exe, with an Always allow option and the buttons Open and Cancel](docs/images/browser_prompt.png)

If the viewer is already open, the picture opens in that window; otherwise the viewer starts. A picture whose link goes to a bigger one (a thumbnail) opens the bigger one. Files added to the play list from the browser are kept in `Downloads\LeiaSR Viewer`, since ordinary downloads are cleared after a day.

**DuckDuckGo and other browsers without the extension: the bookmark button.** DuckDuckGo for Windows only accepts a few password-manager extensions. Open `browser\duckduckgo-button.html` in the browser and drag its button onto the bookmarks bar. Clicking it sends the page's video or biggest picture, like the extension's toolbar button. Where neither works, right-click the picture, choose *Copy image address* and press **Ctrl+V** in the viewer.

Videos that a site's player streams in pieces (Netflix and most video sites other than YouTube) have no single file to open, and the extension says so. For safety, a web page can only send web links and network streams this way, never a camera, a scanner or a file on your PC. `"LeiaSR Viewer.exe" --unregister` removes the `leiasr://` link handler.

## Record in 3D

**R** (or **Record** on the toolbar) records what the viewer shows, with the 3D settings you see (swap, convergence, 3D strength, focus), until you press **R** or **Stop rec** again. It works for anything on screen: a camera, a stream, a video, or pictures and a slideshow. Pictures and pauses keep their real length. Choose:

- **3D format:** side-by-side (full or half width, or crossed), top-bottom (full or half height), red-cyan anaglyph, image | depth, or 2D.
- **Save to a file:** an `.mp4` or `.mkv` video, by default in your Videos folder.
- **Stream to:** an address that receives the 3D video live: `rtmp://server/live/stream-key` for YouTube, Twitch, OBS or a media server, `srt://host:port`, `udp://host:port` or `tcp://host:port` to watch it in VLC or ffplay on another PC (for example `udp://192.168.1.20:5000`, opened there as `udp://@:5000`), or `rtsp://` to a server that accepts it.

The title bar shows `● REC` with the time and where it goes. Recording uses the graphics card's video encoder when there is one (NVIDIA, AMD or Intel), so it keeps up with live sources. Views made from depth are drawn on the processor for recording (panoramas on the graphics card), at a little less detail than on screen, at about 8 frames a second while a camera also gets its AI depth live (measured with an NVIDIA GPU); stereo sources record at their own frame rate. Sound is not recorded.

## Play list

The play list is your own list of pictures and videos, from any folders, in the order you choose. **Ctrl+L** (or **Play list** on the toolbar) opens its window:

- **Add this file** (or `Insert` in the viewer), **Add files…** and **Add folder…** add to the end. A file that is already in the list is not added twice.
- **Move up**, **Move down**, or drag a row to change the order. **Remove** (or `Delete`) takes out the selected rows; **Clear** empties the list after asking.
- **Play** starts a slideshow from the selected row, or from the top. Double-click a row to show just that file. While the list plays, Next / Previous and the slideshow go through the list, the title bar shows `[2/9 in the play list]`, and the row on screen is highlighted. Opening a file some other way goes back to browsing its folder.
- **Save list…** writes an `.m3u8` file, and **Open list…** loads one. Opening, dropping or pasting an `.m3u` or `.m3u8` file plays it. Files that are no longer there are shown in grey.

The play list is kept between sessions.

![The play list window: four pictures with their folders, the one on screen in bold on a blue row, and the buttons Play, Add this file, Add files, Add folder, Move up, Move down, Remove, Clear, Open list and Save list](docs/images/playlist.png)

## Copy and paste

**Ctrl+C** (or **Copy** on the toolbar) opens a menu of what to copy, like the format list in Save. **File and picture** copies the file on screen together with its picture: paste it in File Explorer, an e-mail or a chat to share the file itself, or in a photo editor or document to get the picture. For a video, the picture is the frame on screen. The 3D formats below it (side by side full or half width, crossed, top-bottom full or half height, anaglyph, image | depth, 2D) copy the picture in that format, made with the settings you see: swap, convergence, 3D strength and focus. A 2D photo gets its AI depth views this way, and pictures that are not 16:9 are padded like saved files. Your last pick is ticked; pick from the keyboard with the arrow keys and Enter, or the underlined letter.

**Ctrl+V** (or **Paste**) opens what is on the clipboard: a picture copied from a browser, a screenshot or a photo editor, a picture or video file copied in File Explorer, a folder, or a file path copied as text. A pasted picture is kept as a PNG in `%TEMP%\LeiaSR Viewer\Pasted` for a day. Use **E** to save it somewhere for good, in 2D or in 3D.

## Saving in another format and batch converting

**E** saves the file on screen. Pick the format in the *Save as type* list of the Save dialog. The views are made with the same settings you see: layout, half/full, swap, convergence, 3D strength and focus.

**B** opens the batch converter with the current folder in its list. Add files or folders, choose the output format, and press *Convert*. By default the results go to a `converted` folder next to each file, and files that already exist are skipped. The converter runs in its own window, so the viewer keeps playing while it works.

**16:9 padding.** The display stretches a 3D file to fill its 16:9 screen, so pictures of any other shape are padded with black bars to 16:9 per eye (a half-width side-by-side file comes out exactly 16:9). It is on by default; turn it off with *Pad to 16:9* in the batch converter, which `E` follows too, or `--no-pad` on the command line. For image | depth outputs, the depth map's bars carry the depth of the picture's edge.

Inputs are any pictures and videos the viewer opens; **E** also saves the 3D model on screen. Outputs:

| Format | Pictures | Videos | Written as |
|---|---|---|---|
| Side-by-side, full or half width | ✓ | ✓ | `name_SBS`, `name_HSBS` |
| Side-by-side crossed (R \| L) | ✓ | ✓ | `name_crossed` |
| Top-bottom, full or half height | ✓ | ✓ | `name_TB`, `name_HTB` |
| Anaglyph red-cyan (Dubois) | ✓ | ✓ | `name_anaglyph` |
| Image \| depth, packed | ✓ | ✓ | `name_RGBD` |
| Image + 16-bit depth map | ✓ | | `name_image.png` + `name_image_depth.png` |
| Left and right files | ✓ | | `name_L`, `name_R` |
| MPO / JPS stereo photo | ✓ | | `name.mpo`, `name.jps` |
| 2D (left eye) | ✓ | ✓ | `name_2D` |

Pictures are saved as JPEG, PNG, WebP or TIFF. Videos are saved as H.264 `.mp4` or `.mkv`, and their sound is copied. The file names carry the layout, so the viewer detects it when it opens them.

How each conversion works:

- **2D → 3D:** an AI depth map, then two eye views made with the same view synthesis as the viewer. Strength and focus set how deep it looks.
- **Stereo → depth formats** (image | depth, depth map): the AI depth map of the left view.
- **Stereo → stereo:** the views are rearranged. Half-width views are first stretched back to full size.

Converting a 2D or image | depth video makes new eye views for every frame on the CPU, about 2 frames a second at 1080p. Stereo videos that only change layout convert much faster. A 2D export is slower while a 2D video is also playing in the viewer, because both use the depth model.

Without a window: `"LeiaSR Viewer.exe" --convert FORMAT [options] files or folders`. `FORMAT` is one of `sbs hsbs sbs_rl tb htb anaglyph rgbd depthmap lr mpo jps 2d`. The options are `--out`, `--ext`, `--video-ext`, `--layout`, `--half`, `--strength`, `--focus`, `--swap`, `--model`, `--no-pad`, `--plugins`, `--recursive` and `--overwrite`; `--help` lists them. The packaged app has no console, so progress goes to `%APPDATA%\LeiaSR Viewer\batch.log`.

## Layers

`F7`, or **Layers** on the toolbar (with all buttons shown), opens the list of what is open. Up to 8 files, links, cameras or streams can be open at once, each in a layer of its own with its own 3D settings, zoom and sound. They are loaded, processed and played at the same time, and lie over each other: **Opacity** goes from 100% (opaque) to 0% (invisible), and around its picture, or around a 3D model, a layer is always see-through.

**Add files…** and **Add address** add layers; so does **Add layer** (`Shift+Enter`) beside **Open link** in the bar under the picture, which opens what is in the address box in a new layer, or lets you pick files when the box is empty or unchanged, and so does dropping files on the window with `Ctrl` held, or starting with `"LeiaSR Viewer.exe" --layers a.mp4 b.jpg https://…`. **Empty layer** makes one for whatever you open next. Keys, toolbar and mouse work on the layer picked in the list; `Tab` picks the next.

With two or more layers, each has a tab at the corner of its picture: drag it to move the layer anywhere in the window, tap the eye, the chain or the padlock at its start to hide, link or lock the layer, the arrows beside its number to put it over or under the next one, hold one of the signs at its end and drag to turn it, change its depth or size it, tap it to pick the layer and double-tap it to put the layer back. A photo or video that isn't zoomed in can be dragged itself, and with `Alt` any layer.

| With `Alt` held, on the picture or model | |
|---|---|
| Drag | Move it; a 3D model slides over the ground |
| Right-drag up or down, or the wheel | Z: a picture or video comes out of the screen or goes back into it, a 3D model on the ground goes up or down |
| Middle-drag | Turn and tilt it |
| `Ctrl` and the wheel | Size |

The Layers window has sliders for **Size**, **Depth** or **Height**, **Turn**, **Tilt** and **Lean**. A photo or video turns like a card; leaning far, or seen from behind, it is shown flat, because its two views would no longer lie beside each other. Which layer covers which is still their order in the list.

**Link** layers, and what you do to one happens to all linked ones: zoom, move, size, turn, reset, 3D settings, opacity, show, play, seek and order. Settings change by the same amount, so layers keep their differences. A picture or video linked to a 3D model on the ground stands in the same world, like a board: it goes where the model goes, turns with the scene in perspective, and passes behind and before the models. Opening, removing and sound stay for one layer. **Lock** keeps a layer from being changed, replaced or removed, also by a layer linked to it; it can still be shown, played and heard. A locked 3D model keeps its place on the ground, but turns in view with the ground and the others on it. In the list, `K` links or unlinks and `L` locks or unlocks.

**Record**, **Copy** of the 3D picture, and **Save as** for a picture take all layers as you see them. **Save as** for a video saves only that layer's video. To keep the layers for another time, save the [scene](#scenes).

## Scenes

`Ctrl+S`, or **Save scene** on the toolbar or in the Layers window, saves everything that is open: all layers with their places, turns, sizes, opacity, links and locks, their 3D settings and zoom, the ground, the light and your view. Pick the kind under *Save as type*:

| Type | What you get |
|---|---|
| Scene for this viewer (`.leiascene`) | A small JSON file with the places of the files, relative to the scene and absolute |
| Scene with its files packed in (`.leiascene`) | The same as a ZIP with the files in it, textures too, for another PC |
| 3D file for other programs (`.glb`) | Binary glTF 2.0, for Blender, 3D viewers and web pages |
| 3D file for other programs (`.obj`) | OBJ with its `.mtl` and textures beside it, for older modelling programs |
| 3D file for 3D printing and CAD (`.stl`) | Binary STL: only the shape, in millimetres with Z up |
| 3D file for other programs (`.ply`) | Binary PLY with a colour for every point, for point-cloud and mesh tools |

Open a scene like any file: `O`, drop it, the history, or `"LeiaSR Viewer.exe" scene.leiascene`. It takes the place of everything that is open. If a file is missing, the rest opens and the viewer says which one it was. Packed scenes are unpacked in `%APPDATA%\LeiaSR Viewer\unpacked`, where those not opened for two weeks are cleared. The viewer doesn't save a scene by itself.

**GLB.** It has the 3D models with their materials where they stand, photos as flat cards (the left view of a 3D photo, the current frame of a video), the light, and a camera that sees the scene as you do. Gaussian splats, panoramas and hidden layers are left out, and the viewer names them. Other programs make their own shadows. In Blender, set *Lighting Mode* to *Unitless* when importing, or the light is far too weak.

**OBJ, STL and PLY.** The models stand where they are in the scene, as one file, without the light and camera. OBJ keeps the materials and textures (saved as `name_1.jpg` and so on beside it) and has photos as cards. STL has only the triangles, in millimetres with Z up, as slicers and CAD programs expect: a model 10 cm tall in the scene is 100 mm tall in the slicer. With **Ground**, every model is set to about 2 m across; with **File places** it keeps the size in its file, counted in metres (GLB and FBX are). PLY gives every point a colour, taken from the texture where there is one; point clouds stay point clouds. STL and PLY leave out photos, and STL point clouds.

## Plugins

Press `J`, or **Plugins** on the toolbar, to open the Plugins window. Turn plugins on there, set them up and put them in order, then press **Proceed** (`Ctrl+Enter`): nothing runs until you do. Leave a plugin with changes and the window asks whether to proceed with them. `W` switches all of them off and on again, to compare. They work on photos, videos, panoramas, cameras and streams, but not on 3D models.

Six come with the app, all turned off at first:

| Plugin | What it does | Needs |
|---|---|---|
| **Enhance** | Less noise, clarity, sharpness, brightness and colour. Fast enough for videos. | nothing |
| **Subject** | Blurs, darkens, greys or removes what is behind the subject, and sets the subject apart in depth. | nothing, or a segmentation model such as U²-Net (`.onnx`) for a more exact cut-out and for stereo files |
| **Upscale (ONNX)** | Makes small pictures bigger, with more detail. | an ESRGAN-type `.onnx` model; without one it only enlarges |
| **Upscale (PyTorch)** | The same with the `.pth` and `.safetensors` models ComfyUI uses. | a Python with PyTorch and spandrel, such as ComfyUI's `python_embeded\python.exe`, and a model |
| **Upscale (SeedVR2)** | Makes pictures bigger and restores their detail with ByteDance's SeedVR2, a diffusion model that also takes away blur, noise and compression. Choose 3B, 7B or 7B sharp, and how much bigger. | a SeedVR folder with its `venv` (found by itself in `G:\AI\SeedVR` and a few other places), and its checkpoints in its `ckpts` folder or in `models\SEEDVR2` of a ComfyUI beside it |
| **SAM 3D** | Turns things and people in the picture into 3D models with Meta's SAM 3D Objects and SAM 3D Body. **Make 3D…** then **Proceed** opens a window: click what you want or name it, then **Make 3D**; the scene opens as a layer, placed as in the photo. | SAM 3D Studio with its models downloaded, and its `.venv\Scripts\python.exe` (found by itself in `D:\AI\SAM3D` and a few other places); a graphics card with about 12 GB |

**SAM 3D** doesn't change the picture: it has a command, **Make 3D…**, in the Plugins window: pick it and press **Proceed**. Its window takes the picture on screen (the frame you see, for a video). Click a thing to pick it, Shift+click to add to the last pick, right-click to cut from it; or type what it is (`chair`, `red car`) and press **Find**, or **Find people**. Tick the picks to make, choose how the result opens, and press **Make 3D**. Each run gets a folder in SAM 3D Studio's `outputs`, with the scene, every part's mesh and splat, and the bodies' poses. The first run loads the models, which takes a minute or two; they stay loaded for the next ones and leave the graphics card after 10 idle minutes.

No models are included. An upscaled photo takes a second or two on an RTX 3090 (SeedVR2: 20 seconds or more, and a minute or two the first time, to load the model), so the upscalers are off for videos unless you tick **For videos, cameras and streams too**. A plugin that is slower than the video makes it skip frames; the sound stays in time.

**More plugins.** **Install…** adds one from a `.zip` file, or put its folder in `%APPDATA%\LeiaSR Viewer\plugins` and press **Look again**. **Uninstall…** removes the one picked in the list, with its settings; its files go to the Recycle Bin. The ones that came with the viewer stay: switch them off. A plugin is a program that can do anything on your PC that you can, so turn on only those from people you trust. The viewer asks before it runs one for the first time. [plugins/README.md](plugins/README.md) explains how to write one: a small `plugin.json` and a Python class, running either in the viewer or in a separate Python with PyTorch.

**Saving.** **Save as**, **Copy** and **Record** include the plugins. The batch converter has a tick box for them, and `--convert` uses them with `--plugins`. If a plugin fails while you watch, the viewer says so and shows the picture without it; while saving, the file is not written. If a plugin keeps the viewer from starting properly, start it with `--no-plugins`.

## Build

```powershell
powershell -ExecutionPolicy Bypass -File build.ps1
```

This creates `.venv` (Python 3.12), downloads the Small depth model (about 99 MB; the Large one is left out of the zip even if it is in `models\`), and builds `dist\LeiaSR Viewer\` plus `dist\LeiaSR-Viewer-portable.zip` with PyInstaller.

To run from source: `.venv\Scripts\python app.py [file]`.

The README images can be regenerated on a 3D monitor: `docs\make_sample.py` renders the sample picture, and `docs\capture.py` opens it in the app and captures the window.

`leiasr_core.py` is `sr_viewer.py` from ComfyUI-LeiaSR-Viewer @ 5ce9a0d, with small hooks added (a per-frame video callback, a title prefix, optional bring-to-front).

## License

MIT. See [THIRD_PARTY.md](THIRD_PARTY.md) for the bundled components.

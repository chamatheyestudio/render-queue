# Render Queue for Blender

Add several Blender projects, choose how each one renders, press **Render all**, and walk away.
Every project renders one after another in the background. Blender never opens a window, and your .blend files are never changed.

Built by Matte Black. Free to use and share.

## Getting started (Windows)

1. Double click **Render Queue.exe**. Nothing to install.
2. The first time, Windows may show "Windows protected your PC". Click **More info**, then **Run anyway**. This appears because the app isn't code-signed. After the first run, it won't show again.
3. Drag .blend files onto the window, or click **Add files**.
4. Press **Render all**.

The app uses Microsoft Edge WebView2 to draw its window. It comes with Windows 10 and 11, so there's normally nothing to install. If it's missing, the app says so and opens the download page.

The app finds Blender by itself, including Steam installs. If yours lives somewhere unusual, add it in **Settings > Add Blender**.

## How each choice works

| Setting | What it does |
|---|---|
| Blender version | Uses the Blender the file was saved in. If that one isn't installed, the closest newer version is used, and you're told. |
| Scene, camera, frames, resolution, engine, samples | Leave empty to use what's saved in the file. Fill in only what you want to change. |
| GPU or CPU | Follows Blender's own Preferences. If the file asks for GPU but none is on, you get a warning before rendering. |
| Output folder and name | Type your own, or leave empty to use the file's output path. |
| Shut down when done | Switch above the queue, beside Keep awake. You get 60 seconds to cancel. |

Click a project to open its panel on the right, with tabs for **Settings**, **Checks** and **Log**.

* **Remove** a project with the bin on its row (hover to see it), or press Delete. **Undo** in the message that follows puts it back.
* **Duplicate** a project (right click, or the ··· button) to render another scene or camera from the same file.
* Drag projects by their handle to change the order.
* Changed something in Blender? Just save. The app notices within a few seconds and reads the file again by itself. The **Refresh** button (or F5) does the same on demand.
* Small sounds play when a render starts or stops, a project is removed, one finishes, or something fails. Turn them off in **Settings > Sounds**.

## How long will it take?

* Each project times one test frame by itself as soon as it's added (into a temporary folder, never your output). The time shows in the **Time** column, in seconds for short jobs, and the test frame becomes the project's thumbnail.
* Projects that rendered before show an estimate straight away, from how long they took last time with the same settings.
* **Tonight's order** shows the whole queue as one bar, each project as wide as the time it takes, with the clock time each one ends. The top right says when it should all be done, for example "Done around 3:40 AM".
* While rendering, every project counts down live from its real speed, and the finish time keeps updating.
* Change a setting such as samples or resolution, or save the file again, and it times a new test frame by itself. Never during a render. **Time again** in the ··· menu forces one, and **Settings > Timing** turns automatic timing off for very heavy scenes.
* The first frame after Blender opens also covers one-off setup, so the test times that separately. Making a video from frames isn't included in the estimate.

## What protects your overnight render

| Problem | What the app does |
|---|---|
| Blender crashes halfway | Retries automatically and continues from the last finished frame. If it keeps failing, it moves on to the next project. |
| Why did it fail? | A plain reason shows on the project in the app. The **Log** tab shows Blender's full output. Nothing is written into your render folder. |
| Video file ruined by a crash | Video outputs render as frames first, then become the video in the file's own format and settings, sound included. Turn off "Frames first" to render straight to video. |
| Old frames in the folder | Replaced by default. Choose "Keep them, render the rest" to continue an earlier render. |
| Two projects saving to the same place | Caught before rendering. Splitting one shot's frames across two jobs is allowed. |
| Missing textures or linked files | Listed before rendering so nothing comes out pink by surprise. |
| Simulations not baked | Warned before rendering. |
| Compositor File Output nodes | Shows where they save. Optional switch sends them to the job's folder. |
| Rigs with drivers or scripts | Scripts are allowed by default so rigs move correctly. |
| GPU runs out of memory | Stops that job straight away with a clear reason, and the frame that was rendering is never trusted. |
| Blender freezes | Treated as stuck after 30 silent minutes, then retried. |
| A file is saved again mid-queue | Renders the latest save and notes it, or skips it (Settings). |
| Computer goes to sleep | Kept awake while rendering. |
| Power cut or Windows Update restart | Reopen the app and press Render all. It continues from the last finished frame. |

Windows Update: no app can block a forced restart, so pause updates before a long queue (Settings has a shortcut).

## Updates

The app updates itself. When a new version is out, a bar appears at the top with **Update now**. Click it and the app downloads the new version, checks the file is genuine, swaps itself and reopens. Your queue, settings and logs stay exactly as they were.

* It never updates in the middle of a render. If a queue is running, the update waits until it finishes.
* If the swap fails (for example, antivirus is holding the file), the old version is put back and still works.
* A damaged or tampered download is refused, and nothing changes.
* Turn the automatic check off, or check by hand, in **Settings > Updates**.
* If the app lives in a protected folder such as Program Files, it can't replace itself. The bar shows **Download** instead and opens the release page. Keeping the app on the Desktop or in Documents avoids this.

New versions are published as GitHub Releases. To release one, raise `APP_VERSION` in engine.py (for example to 1.2.0) and push to main. GitHub builds the Windows, Mac and Linux apps and publishes them, and every copy of the app sees the update the next time it opens.

## Logs

Click the folder icon on the left edge of the window. The **Log** tab of a project shows its log inside the app, live while it renders. Each job has its own log, and a summary is saved when the queue finishes.

## Other systems

The same app runs on Mac and Linux.

* **From the source:** install Python 3.10 or newer, run `pip install -r requirements.txt`, then `python app.py`.
* **Ready-made Mac and Linux apps:** download them from the same GitHub release as the Windows app. They update themselves the same way.

Command line, for render machines with no screen:

```
python engine.py add shot1.blend shot2.blend
python engine.py check
python engine.py run --shutdown
```

## Files

| File | Purpose |
|---|---|
| app.py | Starts the app window |
| core.py | Everything the window can do: the queue, checks, estimates, updates |
| webui | The interface: index.html, app.css, app.js and its fonts (Public Sans, JetBrains Mono) |
| updater.py | Checks for, downloads and installs new versions |
| engine.py | Finds Blender, checks jobs, runs the queue, keeps logs |
| rq_worker.py | Runs inside Blender. Works with Blender 2.83 up to 5.x |
| build_windows.bat | Builds Render Queue.exe on any Windows PC with Python |
| .github/workflows/build.yml | Builds Windows, Mac and Linux apps on GitHub, and publishes releases |

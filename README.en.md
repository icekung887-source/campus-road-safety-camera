[ภาษาไทย](README.md) | **English** | [What's new](CHANGELOG.md)

# Campus Road Safety Camera

Turns an existing camera (phone, CCTV or a video file) and one laptop into a road-safety monitor for the road in front of a university. It detects traffic violations, saves privacy-blurred evidence, lets staff confirm each case, and produces weekly reports for administrators. Free software only.

> Student project, not a certified enforcement device. Every record is a *suspicion* that staff must confirm. The system never fines anyone on its own.

## What it detects

| Detection | How | Extra setup |
|---|---|---|
| 🚗 Speeding | Distance travelled inside a calibrated zone of known size | Speed zone (needed by everything) |
| 🚸 Not yielding at a crosswalk | Pedestrian on the crossing while a vehicle enters faster than 15 km/h | Draw the crosswalk |
| 🏍️ No helmet | Helmet model checks rider heads | `models/helmet.pt` (from Releases) |
| ⛔ Wrong way | Vehicle moves against the drawn lane arrow | One-way zone |
| 🚶 Riding on the sidewalk | Moving vehicle on a sidewalk zone for > 1 s | Sidewalk zone |
| 🅿️ No parking | Stationary in a zone longer than 3 min (configurable) | No-parking zone |
| 🚛 Suspected black smoke (experimental) | Dark smoke lingering where a truck/bus just passed | None; daytime only |

Also: 3 s before + 3 s after evidence clips, a Streamlit dashboard (review, confirm, CSV export, statistics), a one-page weekly report with period comparison and recommendations, Telegram alerts, automatic camera reconnect with outage alerts, and image-free aggregate statistics.

## Privacy
Faces and plates of everyone in shown/sent images and clips are blurred. Raw images and clips live in `private/`, open only for confirmed records after entering a staff name (optional PIN), every view is logged, and they are deleted after `retention_days` (30). Blurring is estimated from boxes and can miss; `private/` is not encrypted. Agree a PDPA data policy with the university first.

## Quick start (Windows)
Python 3.10+ (3.12 recommended, tick "Add python.exe to PATH"). Keep the project in a folder with an English name.
1. Download (Code → Download ZIP) and extract. For helmet checks, put `helmet.pt` from Releases into `models/`.
2. Double-click `install.bat` once.
3. Double-click `start_app.bat`. The dark-theme app lets you grab a frame, click the 4 road corners for the speed zone (enter real width/length in metres), draw crosswalk / one-way lane / sidewalk / no-parking zones on the frame, save, toggle checks and Start. Stats and recent violations update live; the sidebar opens the dashboard, the 7-day report and Telegram settings.

No Python? Download [RoadSafetyCam-v2.1-windows.zip](https://github.com/icekung887-source/campus-road-safety-camera/releases/download/v2.1/RoadSafetyCam-v2.1-windows.zip) (339 MB) from [Release v2.1](https://github.com/icekung887-source/campus-road-safety-camera/releases/tag/v2.1), extract and run `RoadSafetyCam.exe`, or make one with `build_exe.bat` after `install.bat`.

Calibration and zones are saved per camera; redo them only if the camera moves.

## Command line
```
pip install -r requirements.txt
python calibrate.py
python calibrate_zones.py
python speed_detector.py --source videos/test.mp4 --limit 30 --helmet --zones --smoke
streamlit run dashboard.py
python report.py --days 7 --open
```
Tests (53, synthetic data, no camera needed): `python test_speed_core.py`, `test_rules.py`, `test_zones.py`, `test_capture.py`, `test_clips_report.py`, `test_smoke.py`.

## Accuracy notes
- Helmet model (trained on a CC BY 4.0 Roboflow dataset): 98% correct decisions, 95% of no-helmet riders caught, 2% false alarms on its test images. Less reliable from a high-angle CCTV view, so `helmet_conf` defaults to 0.6. Fine-tune with images from your own camera for real use.
- Black smoke: tested on real traffic footage with simulated smoke only. It is not an opacity measurement.
- All thresholds were tuned on demo or third-party footage. Test with video from your installation site and measure speed accuracy against a GPS speedometer before relying on it.

See the Thai README for full details of every feature and setting.

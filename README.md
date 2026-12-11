# MindRove Armband 2 Recorder

A local website that records unfiltered MindRove Armband 2 EMG and motion data. The Python process receives the Wi-Fi stream and appends samples to a CSV on its own disk. The browser handles controls, live EMG visualization, and CSV downloads. Everything runs offline after installation.

## Set up

Install 64-bit Python 3.10 or later. Extract the ZIP, open a terminal in the extracted `MindRove_Recorder` folder, and install the SDK while you still have internet access.

**Windows PowerShell**

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe recorder.py
```

**macOS or Linux**

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python recorder.py
```

## Record a session

1. Turn on the Armband 2 and join its Wi-Fi network from the computer running the recorder. Close MindRove Connect or another app that is using the band.
2. Open [http://127.0.0.1:8765](http://127.0.0.1:8765) in a browser on that computer. Select **MindRove Armband 2** and click **Connect**. The default device IP and port are `192.168.4.1` and `4210`.
3. When the EMG traces appear, enter an optional session name and click **Start recording**. Click **Stop and save** when done. Use **Download CSV** beside the session or open the `recordings` folder to get the file.
4. To try the whole workflow without hardware, choose **Demo signal**. Demo recordings include `_demo_` in their filenames. You can run demo mode using `python recorder.py` without installing the SDK.

Recording continues if you close the browser tab. **Disconnect** ends the board connection and closes any active CSV. Keep the terminal running during capture. Press Ctrl+C to stop the server. To specify a different folder or local website port, use `--output /path/to/recordings` or `--port 8766`.

## CSV layout

Each row is one sample returned by the MindRove SDK. The file includes a zero-based sample index, SDK Unix timestamp in seconds, packet number, eight EMG channels in µV, three acceleration axes in g, and three angular velocity axes in degrees per second. The SDK metadata reports a nominal 500 Hz acquisition rate, while MindRove specifies the band’s IMU at 50 Hz. The app saves the IMU fields as delivered alongside each EMG row. The plot auto-scales each channel for display only.

If the stream stops delivering data, the recorder closes the CSV after five seconds and shows an error. It saves the samples it received and does not insert replacement rows. If you see a connection timeout, verify the Wi-Fi connection and device IP, close other consumers, and check the [MindRove troubleshooting guide](https://docs.mindrove.com/main/Troubleshoot.html).

[Armband 2 specifications](https://mindrove.com/armband/) · [SDK acquisition example](https://docs.mindrove.com/main/GettingStarted.html) · [SDK data units](https://docs.mindrove.com/main/DataFormatDesc.html)

## Choose a motion test

Open **Motion tests**, select a test, and click **Start calibration**. The selection is locked while calibrating or recording. Calibrations are retained when switching tests within the same device connection.

| Test | Calibration | Live result |
| --- | --- | --- |
| Vertical motion | Hold still in a comfortable pose, then make three lifts and three drops. Move once during each prompt and hold the end position until the next countdown. | Lift or drop of the armband relative to gravity. Diagonal movements with enough up/down acceleration count, and the forearm can start at a different angle after calibration. |
| Forearm elevation (gravity) | Hold the forearm roughly level, then raise or lower the hand end at the elbow, three times each. Keep twist steady, move once in the four-second prompt, and hold the end pose until the next countdown. | Up/down changes in forearm inclination from your most recent stationary pose. |
| Forearm tilt | Hold still, then raise or lower the hand end of the forearm at the elbow. Keep the wrist and twist steady. Repeat three times per direction from the same starting pose. | Upward or downward motion along the learned tilt direction. You can start from a different tilt angle after calibration. |
| Forearm rotation | Hold still, then twist left or right around the long axis of the forearm. Keep the elbow and wrist angle steady. Repeat three times per direction. | Left/right rotation events based on speed and alignment with the calibrated directions. |
| Wrist flexion / extension / rest | Four rounds of rest, wrist flexion, then wrist extension. Support the forearm. Hold the wrist gesture during each prompt and relax during rest. | Current EMG class or **Uncertain**, plus calibration accuracy on held-out repetitions. |
| Anterior / dorsal | Follow the EMG and movement calibration below. | Anterior or dorsal motion with EMG activation. |

### Set the optional EMG gate

Each test has its own **Require EMG activation** setting and **Threshold (%)**. The gate defaults to enabled for anterior/dorsal and disabled for the other tests. Settings are retained per test while the recorder is running.

- At **100%**, the gate opens at the calibrated threshold. For example, with a calibrated threshold of 20 µV, **75%** opens at 15 µV and **125%** opens at 25 µV. The gate closes when RMS drops below 70% of the effective threshold to avoid flickering near the cutoff.
- Enable the gate before starting calibration to include relaxed and active EMG samples. For an already calibrated test, enable the gate and click **Calibrate EMG gate** to measure the threshold while retaining the movement or wrist model.
- With the gate enabled, motion events require an open gate. In the wrist test, a flexion or extension prediction below the threshold displays **Below EMG threshold**. Rest and uncertain classifications remain visible. The held-out accuracy measures the wrist classifier itself.
- The toggle and percentage can be changed during recording. Each CSV row includes the gate setting, percentage, calibrated threshold, and effective threshold.

### Gravity-referenced forearm elevation

In **Forearm elevation (gravity)**, calibration estimates the elbow movement axis from the gyroscope. It pairs that axis with the up vector measured in the roughly level starting pose to estimate the direction along the forearm. For slow calibration movements, the change in the gravity vector between the held start and end poses can help estimate the axis. The recorder then uses its complementary gravity filter and the dot product of those two directions to estimate elevation. It reports a single up/down event for a sufficient change from the latest stationary pose. Pause briefly at the new angle before another command.

This mode detects changes in the angle of the forearm relative to horizontal. Translating the forearm up or down while holding its angle uses **Vertical motion**. Gravity and a single forearm sensor supply an inclination reference. Joint-angle measurements relative to the upper arm require an upper-arm reference.

The calibration follows sensor-to-segment alignment methods that combine a functional movement axis with a static gravity reference. The gravity estimate uses a lightweight gyroscope/accelerometer complementary filter. [Upper-limb IMU review](https://pmc.ncbi.nlm.nih.gov/articles/PMC10386307/) · [NXP AN3461](https://www.nxp.com/docs/en/application-note/AN3461.pdf) · [Mahony et al.](https://openresearch-repository.anu.edu.au/items/db91f02d-9a17-4ead-bc64-86ed5bc9c6f4)

**Vertical motion** subtracts gravity using the gyroscope and accelerometer, then tracks acceleration along the room’s up/down axis. Calibration evaluates each full lift or drop and repeats unclear trials without discarding earlier repetitions. During live detection, a short initial burst sets the direction and a gesture latch suppresses the opposite acceleration during braking. Sideways acceleration does not disqualify a diagonal gesture. The initial up/down component must reach the calibrated threshold. Start and finish each gesture with a brief pause. The detector is intended for short motions with a clear start and stop. Slow motion or continuous travel at a steady speed is difficult to distinguish with one armband.

Tilt and rotation report dynamic movement events and angular velocity along the test axis. They use a sensor-relative direction and work from different starting orientations when you reproduce the calibrated movement along that axis. The wrist test learns from 250 ms EMG windows and reports performance on held-out repeats from this calibration session.

## Play motion games

Open **Games** at the top of the page. **Wall Rally**, **Beacon Run**, and **Drift Field** all use one up/down axis. Choose **Keyboard** to play with the up and down arrow keys.

For **Armband** controls, select and calibrate one movement. Forearm rotation maps detected **Left** to up and **Right** to down. Tilt, vertical motion, and forearm elevation use their detected **Up** and **Down** events. Wrist extension/flexion uses the current wrist class and stops on rest or an uncertain result.

All games use a fixed movement speed. Movement follows the most recent direction after the game starts or after **Clear direction**. In the games, forearm rotation and tilt accept the first qualifying gyro update without waiting for a quiet interval or cooldown. The Motion tests readout keeps its existing confirmation rules. The object stays stopped until a new direction is registered. When **Require EMG activation** is enabled, the first direction detected at or above the effective threshold stays locked for that activation. Going below threshold stops movement and clears the direction. For the next command, cross the threshold again and produce a new direction.

The CSV recorder continues to save the selected movement test and raw signals locally.

## Calibrate anterior and dorsal motion

1. Put on the band in the location you’ll use for recording. Connect it, then select **Anterior / dorsal (EMG + IMU)** and click **Start calibration**.
2. Keep your forearm supported and relaxed during **Stay still and relaxed**. With the EMG gate enabled, contract at the level you’ll use for a command during **Contract your forearm muscles** and keep the forearm still.
3. Follow the six alternating **anterior** and **dorsal** prompts. Return to a steady starting pose during each countdown. At the movement prompt, move the forearm **once** in the prompted direction and hold at the end. The recorder learns a separate direction from each set of examples. The directions can differ by less than 180° as long as the movements are distinguishable. Keep the band fixed relative to the forearm.
4. Once **Calibrated** appears, contract as you begin a movement. Relax and steady your arm between commands. The panel shows live EMG RMS, the calibrated activation threshold, the selected motion signal along the learned axis, and the last event.
5. Use **Start recording** as before. Recalibrate each time you put on or reposition the band, or reconnect. In **Demo signal**, the movements and muscle activation run automatically.

The detector estimates gravity in the armband’s coordinate frame using the gyroscope and accelerometer. It subtracts that estimate from acceleration and calibrates both the resulting linear acceleration and the gyroscope’s angular velocity. It uses the signal that better distinguishes repeated examples, with a slight preference for the accelerometer. The status badge shows which one was selected. Test the same movement in multiple starting orientations before collecting data. This measures dynamic motion at the armband. Stationary pose, wrist motion relative to the forearm, and absolute arm position require other measurements. Very slow movement, sensor slippage, or prolonged acceleration can reduce detection accuracy.

New CSV files append the detector fields after the original raw columns. `emg_rms_uv` is the pooled 150 ms AC RMS. `emg_calibrated_threshold_uv` is the baseline threshold, `emg_threshold_uv` is the effective threshold after applying `emg_threshold_percent`, and `emg_gate_open` is 1 when the enabled gate qualifies. `emg_gate_enabled` records the toggle. `anterior_accel_g` is the acceleration projected onto the axis separating the two calibrated directions, with the positive side closer to anterior. For gyroscope sessions, `anterior_angular_velocity_dps` gives the equivalent projection in degrees per second. `motion_source` indicates which projection is active. Estimates update at 50 Hz and are held between updates. `motion_event` marks one row per detection. Calibration-dependent fields are empty until calibrated. `motion_test` identifies the selected test. `test_result` is the current wrist class or most recent motion direction, and `test_angular_velocity_dps` is populated for tilt and rotation. `vertical_accel_g` is positive for upward acceleration and negative for downward acceleration in Vertical motion mode. The gravity-referenced elevation test logs `forearm_elevation_deg` and `forearm_elevation_change_deg` from the most recent stationary pose. Existing recordings remain readable in the site.

### Update an existing Windows installation

Stop the recorder with Ctrl+C. Extract the updated ZIP. From the updated `MindRove_Recorder` folder, copy `recorder.py`, `motion.py`, `wrist.py`, `game_input.py`, and the `web` folder into your existing recorder folder. This allows you to keep the existing `.venv` and `recordings` folder. Restart with `.\.venv\Scripts\python.exe recorder.py` in PowerShell and reload the page.

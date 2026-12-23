# Fleet Manager

Fleet Manager shows the recordings of the comma device in a browser on the same network. Turn it on with "Enable Local File Server", and scan the QR code under "DashCam footage" to log in, or open http://IP_ADDRESS:8082 and enter the password that is shown there.

The network can be Wi-Fi, a mobile hotspot, or tethering on the comma device.

## What is possible when

| | driving | park | off |
|---|---|---|---|
| see the list, mark this moment, save | ✓ | ✓ | ✓ |
| play and download, which only copies the original video | | ✓ | ✓ |
| download the CAN messages | | ✓ | ✓ |
| export and restore the settings | | ✓ | ✓ |
| lock and unlock the doors, when it is turned on in the settings | | ✓ | |
| merge cameras, play a version for browsers without HEVC, index new trips | | | ✓ |

`vehicle.py` decides this from the params `IsOnroad` and `InPark`. The UI writes `InPark`, because msgq only has room for 15 readers of `carState`. Everything that is still running gets stopped as soon as it isn't allowed anymore.

## How it works

- `manage_fleetmanager.py` is started by the manager as a daemon, like athenad. A daemon isn't part of `managerState`, so when something goes wrong here, it can't disengage openpilot. It runs everything at the lowest priority, and restarts what crashes.
- `fleet_manager.py` is the web server, with the page in `templates/index.html` and `static/app.js`.
- `indexer.py` reads the qlog of every new segment once, for the time, the place and the events: hard brakes, takeovers and marks. Segments with a hard brake are saved.
- `library.py` turns that into trips, and names the downloads: `2026-12-23_0830_重煞車_中山區_前鏡頭.mp4`. The folders on the device keep their own names, because uploading, deleting and saving depend on those.
- `media.py` makes the videos. Merging does one segment at a time, so it can continue after the car has been used.
- `signals.py` packs the CAN messages of a few minutes from the full log, for finding out what a message means. Every segment has its own `rlog.zst`, which `LogReader` can read. The position, video, sound, settings and serial numbers are left out. The VIN can be in there, because openpilot sometimes asks the car for it at the start of a trip.
- `settings_backup.py` exports and restores the settings. Only the settings that are listed there are written to the file or accepted from it. When the power is lost during a restore, the manager finishes it at the next start.
- `doors.py` asks `card` to lock or unlock the doors, because only `card` may send CAN messages. `card` checks again that the car is in park and at standstill, sends the command once, and answers when the car reports the new state. See `selfdrive/car/door_locks.py`.
- Saved segments are deleted last when the disk is full, up to 30% of the disk. See `system/loggerd/deleter.py`.

## Credits

[actuallylemoncurd](https://github.com/actuallylemoncurd), [AlexandreSato](https://github.com/alexandreSato), [ntegan1](https://github.com/ntegan1), and [royjr](https://github.com/royjr) made the original fleet manager.

`taiwan_towns.json` is made from [taiwan-atlas](https://github.com/dkaoster/taiwan-atlas) 2021.9.20 (MIT license, Copyright (c) 2020 Daniel Kao), which is derived from the [township boundaries](https://data.gov.tw/dataset/7441) of the Ministry of the Interior.

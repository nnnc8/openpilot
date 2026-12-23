# Fleet Manager

Fleet Manager shows the recordings of the comma device in a browser on the same network. Turn it on with "Enable Local File Server", and scan the QR code under "DashCam footage" to log in, or open http://IP_ADDRESS:8082 and enter the password that is shown there.

The network can be Wi-Fi, a mobile hotspot, or tethering on the comma device.

## What is possible when

| | driving | park | off |
|---|---|---|---|
| see the list, mark this moment, save | ✓ | ✓ | ✓ |
| play and download, which only copies the original video | | ✓ | ✓ |
| download the CAN messages or the device load | | ✓ | ✓ |
| merge cameras, play a version for browsers without HEVC, index new trips | | | ✓ |

`vehicle.py` decides this from the params `IsOnroad` and `InPark`. The UI writes `InPark`, because msgq only has room for 15 readers of `carState`. Everything that is still running gets stopped as soon as it isn't allowed anymore.

## How it works

- `manage_fleetmanager.py` is started by the manager as a daemon, like athenad. A daemon isn't part of `managerState`, so when something goes wrong here, it can't disengage openpilot. It runs everything at the lowest priority, and restarts what crashes.
- `fleet_manager.py` is the web server, with the page in `templates/index.html` and `static/app.js`.
- `indexer.py` reads the qlog of every new segment once, for the time, the place and the events: hard brakes, takeovers and marks. Segments with a hard brake are saved.
- `library.py` turns that into trips, and names the downloads: `2026-12-23_0830_重煞車_中山區_前鏡頭.mp4`. The folders on the device keep their own names, because uploading, deleting and saving depend on those.
- `media.py` makes the videos. Merging does one segment at a time, so it can continue after the car has been used.
- `signals.py` packs smaller logs of up to 30 minutes, to send to somebody else. One has all of the CAN messages, for finding out what they mean. The other has the temperatures, the CPU usage and how long the models take, for judging whether a driving model is too much for the device. Every segment has its own file, which `LogReader` can read. The position, video, sound, settings and serial numbers are left out. The VIN can be among the CAN messages, because openpilot sometimes asks the car for it at the start of a trip.
- Saved segments are deleted last when the disk is full, up to 30% of the disk. See `system/loggerd/deleter.py`.

## Credits

[actuallylemoncurd](https://github.com/actuallylemoncurd), [AlexandreSato](https://github.com/alexandreSato), [ntegan1](https://github.com/ntegan1), and [royjr](https://github.com/royjr) made the original fleet manager.

`taiwan_towns.json` is made from [taiwan-atlas](https://github.com/dkaoster/taiwan-atlas) 2021.9.20 (MIT license, Copyright (c) 2020 Daniel Kao), which is derived from the [township boundaries](https://data.gov.tw/dataset/7441) of the Ministry of the Interior.

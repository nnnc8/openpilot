# Fleet Manager

Fleet Manager shows the recordings of the comma device in a browser on the same network. Turn it on with "Enable Local File Server", and scan the QR code under "DashCam footage" to log in, or open http://IP_ADDRESS:8082 and enter the password that is shown there.

The network can be Wi-Fi, a mobile hotspot, or tethering on the comma device.

## What is possible when

| | driving | park or off |
|---|---|---|
| see the list, mark this moment, save | ✓ | ✓ |
| play and download, which only copies the original video | | ✓ |
| find a moment on the map | | ✓ |
| merge cameras, play a version for browsers without HEVC | | ✓ |
| download the CAN messages or the device load | | ✓ |
| export and restore the settings | | ✓ |
| lock and unlock the doors, only while the car is on, and when it is turned on in the settings | | ✓ |
| delete trips, except for the one that is being recorded | | ✓ |

`vehicle.py` decides this from the params `IsOnroad` and `InPark`. The UI writes `InPark`, because msgq only has room for 15 readers of `carState`. Everything that is still running gets stopped as soon as it isn't allowed anymore.

## The map

A trip shows the track of the car next to the video. Dragging the point along the track, or tapping the track, goes to the video of that place, and the point follows while the video plays.

- The track comes from the GPS positions in the qlog, one per second. That's why trips with only the small files left still have one. A dashed line is where there was no position, for example in a tunnel.
- Loading the video for every position would be too slow while dragging. `media.py` makes a sheet of small pictures of every segment instead, one picture for every 3 seconds, when the page asks for it.
- The phone loads the base map from the [National Land Surveying and Mapping Center](https://maps.nlsc.gov.tw/), which sees what area is shown. The track itself is only sent from the device to the phone. Without an internet connection, the track is shown on an empty background.
- On a phone, one finger on the map scrolls the page, and two fingers move the map.

## Losing power

Without a comma power, the device turns off together with the car. Nothing can wait until the car is off, and everything can stop halfway:

- New trips are indexed while driving, one segment every few seconds.
- `manage_fleetmanager.py` writes the recordings to the disk every 5 seconds, and every second in park. Otherwise up to half a minute would be missing.
- Files that have to survive are written under another name first. What was copied or encoded for playing is made again.
- The last segment ends in the middle of a frame or a log message, and the log ends earlier than the video. `rlog.lock` stays behind, so `CurrentRoute` and `IsOnroad` tell what is being recorded.
- The clock starts in the past, until there is a connection or a GPS position. A trip without either of them has no date, and is listed after the one that was recorded before it. Logins don't depend on the clock.

## When the disk is full

`system/loggerd/deleter.py` keeps 10% of the disk free. It takes the large files away from the oldest segments, one stage after the other. The wide camera is kept the shortest, together with the rlog. The driver camera is kept 2 times as long, the road camera 4 times, and the small copy of the road camera 40 times, together with the qlog. That works for any size of the disk. For example, 100 GB for recordings are enough for 2.6, 5, 10 and 100 hours of driving.

- Segments with only the small files left are moved to `realdata_archive`, because the uploader and others keep going through everything in `realdata`.
- Saved segments stay complete, up to 30% of the disk. After that, the oldest ones are treated like the others.
- Trips that are deleted on the page are moved to `realdata_trash`, so that they are gone at once, and the deleter does the rest.
- `storage.py` estimates how long everything is kept, from the size of the last recordings.

## How it works

- `manage_fleetmanager.py` is started by the manager as a daemon, like athenad. A daemon isn't part of `managerState`, so when something goes wrong here, it can't disengage openpilot. It runs everything at the lowest priority, and restarts what crashes.
- `fleet_manager.py` is the web server, with the page in `templates/index.html`, `static/app.js` and `static/map.js`.
- `indexer.py` reads the qlog of every new segment once, for the time, the place, the track and the events: hard brakes, takeovers and marks. Segments with a hard brake are saved.
- `library.py` turns that into trips, and names the downloads: `2026-12-23_0830_重煞車_中山區_前鏡頭.mp4`. The folders on the device keep their own names, because uploading, deleting and saving depend on those.
- `media.py` makes the videos. Merging does one segment at a time, so it can continue the next time the car is in park.
- `signals.py` packs smaller logs of up to 30 minutes, to send to somebody else. One has all of the CAN messages, for finding out what they mean. The other has the temperatures, the CPU usage and how long the models take, for judging whether a driving model is too much for the device. Every segment has its own file, which `LogReader` can read. The position, video, sound, settings and serial numbers are left out. The VIN can be among the CAN messages, because openpilot sometimes asks the car for it at the start of a trip.
- `settings_backup.py` exports and restores the settings. Only the settings that are listed there are written to the file or accepted from it. When the power is lost during a restore, the manager finishes it at the next start.
- `doors.py` asks `card` to lock or unlock the doors, because only `card` may send CAN messages. `card` checks again that the car is in park and at standstill, sends the command once, and answers when the car reports the new state. See `selfdrive/car/door_locks.py`.

## Credits

[actuallylemoncurd](https://github.com/actuallylemoncurd), [AlexandreSato](https://github.com/alexandreSato), [ntegan1](https://github.com/ntegan1), and [royjr](https://github.com/royjr) made the original fleet manager.

`taiwan_towns.json` is made from [taiwan-atlas](https://github.com/dkaoster/taiwan-atlas) 2021.9.20 (MIT license, Copyright (c) 2020 Daniel Kao), which is derived from the [township boundaries](https://data.gov.tw/dataset/7441) of the Ministry of the Interior.

The base map is the 臺灣通用電子地圖 of the National Land Surveying and Mapping Center (內政部國土測繪中心), which is free to use without an application. `static/leaflet` is [Leaflet](https://leafletjs.com) 1.9.4 (BSD-2-Clause license).

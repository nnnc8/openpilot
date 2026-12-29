# Fleet Manager

Fleet Manager shows the recordings of the comma device in a browser on the same network.

Nothing on the screen of the device shows that this page exists, because the owner wants to be the only one who knows. To log in, open Settings > Device and tap "Serial" five times in a row. That shows a QR code, the password for http://IP_ADDRESS:8082, and the switches for this page and for the door locks. A new password logs out every phone. The login page doesn't tell how to get there, but the pages behind the login do.

The network can be Wi-Fi, a mobile hotspot, or tethering on the comma device.

## What is possible when

| | driving | park or off |
|---|---|---|
| see the list, mark this moment, save | ✓ | ✓ |
| play and download, which only copies the original video | | ✓ |
| find a moment on the map | | ✓ |
| make a small copy for sharing, merge cameras, play a version for browsers without HEVC | | ✓ |
| download the CAN messages or the device load | | ✓ |
| download a report about a problem | | ✓ |
| see the settings | ✓ | ✓ |
| change, export and restore the settings | | ✓ |
| see the version and the driving model | ✓ | ✓ |
| go back to the built-in driving model, or to one that was installed before | | ✓ |
| install another driving model, download and install an update, only while the car is off | | ✓ |
| lock and unlock the doors, only while the car is on, and when it is turned on in the settings | | ✓ |
| turn the remote access on or off | | ✓ |
| use the remote access (only a few commands that read while driving) | ✓ | ✓ |
| delete trips, except for the one that is being recorded | | ✓ |

`vehicle.py` decides this from the params `IsOnroad` and `InPark`. The UI writes `InPark`, because msgq only has room for 15 readers of `carState`. It does that every second, in shared memory. After 5 seconds without it, for example because the UI crashed, the car counts as driving. Everything that is still running gets stopped as soon as it isn't allowed anymore.

## On the home screen of a phone

「加到手機主畫面」 at the bottom of the list explains how to add it. It then opens like an app, without the address bar. This was made for iPhones, and has some limits there:

- An app on the home screen doesn't share the login of Safari, so the address of the icon has a key. It stops working when the password changes.
- A hotspot can give the device another address every time. `mdns.py` answers for `dsf.local`, so that the icon can use a name instead. `/app` tests whether the phone finds that name, and otherwise the icon remembers the current address.
- The phone keeps a copy of `/app`, and shows it with some hints when it can't reach the device. It also looks for the device at the other addresses that the hotspot of an iPhone can give out.
- iOS shows a downloaded file on top of the whole app, without a way back. That's why the app opens downloads from port 8083. It's the same website, but another address opens in a small browser that can be closed. The link has a ticket instead of the login, which only opens that one file, for 15 minutes.

## The map

A trip shows the track of the car next to the video. Dragging the point along the track, or tapping the track, goes to the video of that place, and the point follows while the video plays.

- The track comes from the GPS positions in the qlog, one per second. That's why trips with only the small files left still have one. A dashed line is where there was no position, for example in a tunnel.
- Loading the video for every position would be too slow while dragging. `media.py` makes a sheet of small pictures of every segment instead, one picture for every 3 seconds, when the page asks for it.
- The phone loads the base map from the [National Land Surveying and Mapping Center](https://maps.nlsc.gov.tw/), which sees what area is shown. The track itself is only sent from the device to the phone. Without an internet connection, the track is shown on an empty background.
- On a phone, one finger on the map scrolls the page, and two fingers move the map.

## Remote access

`remote_access.py` lets the owner reach SSH of the device from another network, with [Tailscale](https://tailscale.com). It's off by default, and turned on at 「設定」 > 「遠端連線」, where the owner also logs in.

- The full SSH is only reachable while the car is off or in park and this page is turned on, and is stopped within about two seconds when the car leaves park. It checks that itself too, in case `manage_fleetmanager.py` is waiting for the disk. It has the lowest priority, like everything here, and openpilot doesn't wait for it. It starts after the car has been parked for 30 seconds, because the car also looks off while the device starts. Turning on the car interrupts it too, until the UI has seen that the car is in park.
- While the car isn't parked, `remote_access_driving.py` runs instead, from 30 seconds after the car left park until it is parked again. Tailscale then doesn't pass on port 22, and an sshd of its own at port 2222 always runs `driving_shell.py`, which only knows `status`, `log`, `trips` and `get` (for qlog and rlog). Tailscale starts with every connection blocked, until port 22 is closed. It uses a copy of the login, so that the closed port isn't remembered in park, also by an older version of openpilot. Neither sshd nor the commands can use sudo, forward ports, write files or open a terminal, only one command runs at a time, and copying is limited to 1 MB/s. The logs have the position, and `get` gives them to everyone with a key, but `log` leaves it out. Never add a command that writes or takes a path. It has its own host key, so the first connection asks to accept it: `ssh -p 2222 comma@dsf-c3 status`.
- This is only about Tailscale. On the same Wi-Fi, the SSH of the system is always reachable with a key, like in openpilot itself.
- In park, SSH itself is the one of the system, with its normal priority. Stopping the remote access closes the connections, but a command that doesn't read or write anything can go on. So while the car is on, only run short commands, and never anything that restarts openpilot.
- The programs are downloaded from Tailscale once, about 38 MB, and only used when they have the hash in the source. To update them, change `VERSION` and `SHA256` together. A file with another hash, or three downloads that were cut off, stop it until the owner turns it off and on again, also after a restart, because the connection is usually the hotspot of a phone.
- Everything is in `/data/tailscale`, so it stays after an update. The login is in `tailscaled.state` there, which only the user of the device can read. It is never logged, and isn't part of the reports or the settings file. The page shows the account, so that the owner can see when it isn't theirs.
- It runs without root and without a network interface of its own, so it can't change the network of the device. Connections from the tailnet arrive at `127.0.0.1`, at every port. That's only for the devices that the owner lets into the tailnet, SSH still asks for a key, and this page for its password.
- SSH and its keys can only be turned on at the device, so the password of this page isn't enough to get in.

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
- `fleet_manager.py` is the web server. The dashcam page is in `templates/index.html`, `static/app.js` and `static/map.js`.
- `indexer.py` reads the qlog of every new segment once, for the time, the place, the track and the events: hard brakes, takeovers and marks. Segments with a hard brake are saved.
- `library.py` turns that into trips, and names the downloads: `2026-12-23_0830_重煞車_中山區_前鏡頭.mp4`. The folders on the device keep their own names, because uploading, deleting and saving depend on those.
- `media.py` makes the videos. Merging does one segment at a time and a small copy 10 seconds at a time, so they can continue the next time the car is in park. A small copy is made for LINE: up to 5 minutes of H.264, at most 1280 pixels wide and about 20 MB per minute, without the sound, and without the place in its name.
- `signals.py` packs smaller logs of up to 30 minutes, to send to somebody else. One has all of the CAN messages, for finding out what they mean. The other has the temperatures, the CPU usage and how long the models take, for judging whether a driving model is too much for the device. Every segment has its own file, which `LogReader` can read. The position, video, sound, settings, serial numbers and the VIN are left out. The VIN is also among the CAN messages, because openpilot asks the car for it at the start of a trip.
- `reports.py` packs what is needed to find out what went wrong at one moment. `rlog.zst` has the 1 or 2 minutes before it and 30 seconds after it, with everything that has to do with driving, about 7 MB per minute. `info.json` has the note of the user, the `logMonoTime` of the moment, the version and the settings, both at the start of that trip and now. `errors.txt` has the errors of those segments and the last crashes. `video.mp4` is the small video of the road camera, unless the user leaves it out. The page says that a video shows places. Otherwise the same things are left out as in the smaller logs, except for the settings.
- `settings_backup.py` exports and restores the settings. Only the settings that are listed there are written to the file or accepted from it. When the power is lost during a restore, the manager finishes it at the next start.
- `settings_page.py` describes the same settings for the page, with the texts of the device. The page can only change what `settings_backup.py` lists, so the doors, the password and SSH can only be turned on at the device. Changes are applied all at once, and never while driving or while openpilot is engaged. In park, openpilot restarts then, like it does for the toggles on the device, so that no setting changes the driving in the middle of a trip. When the car is off, they take effect at the next start.
- `models.py` runs `tools/model_selector.py` like the settings on the device do, one at a time, and only with models of its signed list. Compiling a model needs the GPU and a lot of memory, so that is only possible while the car is off. When the car is turned on in the meantime, it is stopped within a second, together with everything it started. For the model selector that is the same as losing its power: the selected model stays the same, and what was downloaded is used the next time. The built-in model can always be selected, also without the list. A model that takes more than 40 ms for a frame can't keep up with the cameras, so the model selector refuses it, and the one in use stays selected. Installing it again also measures it again.
- `updates.py` asks `updated` to check and to download, with the same signals as the settings on the device, and shows what it writes to its params. The branch can only be changed on the device.
- `doors.py` asks `card` to lock or unlock the doors, because only `card` may send CAN messages. `card` checks again that the car is in park and at standstill, sends the command once, and answers when the car reports the new state. See `selfdrive/car/door_locks.py`.

## Credits

[actuallylemoncurd](https://github.com/actuallylemoncurd), [AlexandreSato](https://github.com/alexandreSato), [ntegan1](https://github.com/ntegan1), and [royjr](https://github.com/royjr) made the original fleet manager.

`taiwan_towns.json` is made from [taiwan-atlas](https://github.com/dkaoster/taiwan-atlas) 2021.9.20 (MIT license, Copyright (c) 2020 Daniel Kao), which is derived from the [township boundaries](https://data.gov.tw/dataset/7441) of the Ministry of the Interior.

The base map is the 臺灣通用電子地圖 of the National Land Surveying and Mapping Center (內政部國土測繪中心), which is free to use without an application. `static/leaflet` is [Leaflet](https://leafletjs.com) 1.9.4 (BSD-2-Clause license).

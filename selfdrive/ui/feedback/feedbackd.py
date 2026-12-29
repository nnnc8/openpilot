#!/usr/bin/env python3
import cereal.messaging as messaging
from cereal import log
from openpilot.common.swaglog import cloudlog

EventName = log.OnroadEvent.EventName


def main():
  pm = messaging.PubMaster(['userBookmark'])
  sm = messaging.SubMaster(['bookmarkButton', 'onroadEvents'])
  distance_button = False

  while True:
    sm.update()

    # with the distance button, see bookmark_button.py
    distance_button_prev = distance_button
    distance_button = any(e.name == EventName.bookmarkedByButton for e in sm['onroadEvents'])

    if sm.updated['bookmarkButton'] or (distance_button and not distance_button_prev):
      cloudlog.info("Bookmark button pressed!")
      pm.send('userBookmark', messaging.new_message('userBookmark', valid=True))


if __name__ == '__main__':
  main()

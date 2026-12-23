#!/usr/bin/env python3
import cereal.messaging as messaging
from openpilot.common.swaglog import cloudlog


def main():
  pm = messaging.PubMaster(['userBookmark'])
  sm = messaging.SubMaster(['bookmarkButton'])

  while True:
    sm.update()

    if sm.updated['bookmarkButton']:
      cloudlog.info("Bookmark button pressed!")
      pm.send('userBookmark', messaging.new_message('userBookmark', valid=True))


if __name__ == '__main__':
  main()

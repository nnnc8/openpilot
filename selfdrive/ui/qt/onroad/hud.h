#pragma once

#include <QElapsedTimer>
#include <QPainter>
#include <QTimer>

#include "selfdrive/ui/ui.h"

class HudRenderer : public QObject {
  Q_OBJECT

public:
  HudRenderer();
  void updateState(const UIState &s);
  void draw(QPainter &p, const QRect &surface_rect);

private:
  void drawStatusPanel(QPainter &p);
  void drawCurrentSpeed(QPainter &p, const QRect &surface_rect);
  void drawPersonality(QPainter &p, const QRect &surface_rect);
  void drawBlindspot(QPainter &p, const QRect &surface_rect, bool left, bool blinker);
  void drawTurnSignal(QPainter &p, const QRect &surface_rect, bool left, bool blindspot);

  float speed = 0;
  float set_speed = 0;
  bool is_cruise_set = false;
  bool is_cruise_available = true;
  bool is_metric = false;
  bool v_ego_cluster_seen = false;
  bool brake_lights = false;
  bool alka_active = false;
  bool enabled = false;
  bool selfdrive_lost = false;
  bool steering_paused = false;
  bool experimental_mode = false;
  bool curve_slowdown = false;
  bool has_alert = false;
  UIStatus status = STATUS_DISENGAGED;

  bool blindspot_left = false;
  bool blindspot_right = false;
  bool blinker_left = false;
  bool blinker_right = false;
  bool show_blinkers = false;
  bool blink_on = true;
  QTimer *blink_timer;
  QPixmap signal_imgs[2][2];  // left and right, the two frames of the animation
  QPixmap blindspot_img[2];

  bool show_personality = false;
  int personality = -1;
  QElapsedTimer personality_changed;
};

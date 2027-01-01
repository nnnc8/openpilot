#include "selfdrive/ui/qt/onroad/hud.h"

#include <cmath>

#include "selfdrive/ui/qt/tesla_theme.h"
#include "selfdrive/ui/qt/util.h"

constexpr int SET_SPEED_NA = 255;
constexpr int BLINK_INTERVAL_MS = 400;
constexpr int PERSONALITY_SHOWN_MS = 4000;

HudRenderer::HudRenderer() {
  const QString path = "../assets/tesla_theme/signals/turn_signal_%1.png";
  const QTransform mirror = QTransform().scale(-1, 1);
  signal_imgs[0][0] = QPixmap(path.arg("1"));
  signal_imgs[0][1] = QPixmap(path.arg("2"));
  blindspot_img[0] = QPixmap(path.arg("blindspot"));
  for (int i = 0; i < 2; ++i) {
    signal_imgs[1][i] = signal_imgs[0][i].transformed(mirror);
  }
  blindspot_img[1] = blindspot_img[0].transformed(mirror);

  blink_timer = new QTimer(this);
  connect(blink_timer, &QTimer::timeout, this, [this] { blink_on = !blink_on; });
}

void HudRenderer::updateState(const UIState &s) {
  const SubMaster &sm = *(s.sm);
  const auto selfdrive_state = sm["selfdriveState"].getSelfdriveState();
  is_metric = s.scene.is_metric;
  status = s.status;
  alka_active = s.scene.alka_active;
  enabled = selfdrive_state.getEnabled();
  selfdrive_lost = s.scene.selfdrive_lost;
  steering_paused = s.scene.steering_paused;
  experimental_mode = selfdrive_state.getExperimentalMode();
  has_alert = sm.rcv_frame("selfdriveState") > s.scene.started_frame &&
              selfdrive_state.getAlertSize() != cereal::SelfdriveState::AlertSize::NONE;

  blindspot_left = s.scene.blind_spot_left;
  blindspot_right = s.scene.blind_spot_right;
  show_blinkers = s.scene.tim_signals;
  const bool blinking = s.scene.turn_signal_left || s.scene.turn_signal_right;
  if (blinking && !(blinker_left || blinker_right)) {
    // The arrow shows at once, and only then starts to blink
    blink_on = true;
    blink_timer->start(BLINK_INTERVAL_MS);
  } else if (!blinking) {
    blink_timer->stop();
  }
  blinker_left = s.scene.turn_signal_left;
  blinker_right = s.scene.turn_signal_right;

  show_personality = s.scene.driving_personalities_ui_wheel;
  if (personality != s.scene.personality_profile) {
    personality = s.scene.personality_profile;
    personality_changed.start();
  }

  if (sm.rcv_frame("carState") < s.scene.started_frame) {
    is_cruise_set = false;
    set_speed = SET_SPEED_NA;
    speed = 0.0;
    return;
  }

  const auto &controls_state = sm["controlsState"].getControlsState();
  const auto &car_state = sm["carState"].getCarState();

  // Handle older routes where vCruiseCluster is not set
  set_speed = car_state.getVCruiseCluster() == 0.0 ? controls_state.getVCruiseDEPRECATED() : car_state.getVCruiseCluster();
  is_cruise_set = set_speed > 0 && set_speed != SET_SPEED_NA;
  is_cruise_available = set_speed != -1;
  brake_lights = car_state.getBrakeLights();
  curve_slowdown = sm["longitudinalPlanTOP"].getLongitudinalPlanTOP().getSmartCruiseControl().getVision().getActive();

  if (is_cruise_set && !is_metric) {
    set_speed *= KM_TO_MILE;
  }

  // Handle older routes where vEgoCluster is not set
  v_ego_cluster_seen = v_ego_cluster_seen || car_state.getVEgoCluster() != 0.0;
  float v_ego = v_ego_cluster_seen ? car_state.getVEgoCluster() : car_state.getVEgo();
  speed = std::max<float>(0.0f, v_ego * (is_metric ? MS_TO_KPH : MS_TO_MPH));
}

void HudRenderer::draw(QPainter &p, const QRect &surface_rect) {
  p.save();

  // Dark behind the numbers, red while the brake lights are on
  QLinearGradient bg(0, UI_HEADER_HEIGHT * 0.6, 0, UI_HEADER_HEIGHT);
  bg.setColorAt(0, brake_lights ? tesla_theme::warning_red(190) : QColor(0, 0, 0, 120));
  bg.setColorAt(1, Qt::transparent);
  p.fillRect(0, 0, surface_rect.width(), UI_HEADER_HEIGHT, bg);

  if (blindspot_left) drawBlindspot(p, surface_rect, true, blinker_left);
  if (blindspot_right) drawBlindspot(p, surface_rect, false, blinker_right);

  if (is_cruise_available || alka_active || selfdrive_lost) {
    drawStatusPanel(p);
  }
  drawCurrentSpeed(p, surface_rect);

  if (show_blinkers) {
    if (blinker_left) drawTurnSignal(p, surface_rect, true, blindspot_left);
    if (blinker_right) drawTurnSignal(p, surface_rect, false, blindspot_right);
  }

  if (show_personality && !has_alert && !personality_changed.hasExpired(PERSONALITY_SHOWN_MS)) {
    drawPersonality(p, surface_rect);
  }

  p.restore();
}

// What the system controls right now, and the speed it is set to
void HudRenderer::drawStatusPanel(QPainter &p) {
  const QRect panel(40, 40, 304, 304);
  p.setPen(Qt::NoPen);
  p.setBrush(QColor(0, 0, 0, 175));
  p.drawRoundedRect(panel, 20, 20);

  QString text = tr("Standby");
  QColor color = tesla_theme::text_muted();
  if (selfdrive_lost) {
    text = tr("No signal");
    color = tesla_theme::danger();
  } else if (status == STATUS_OVERRIDE) {
    text = tr("You drive");
    color = tesla_theme::text();
  } else if (steering_paused) {
    text = tr("Not steering");
    color = tesla_theme::caution();
  } else if (enabled) {
    text = curve_slowdown ? tr("Curve") : experimental_mode ? tr("Experimental") : tr("Full assist");
    color = tesla_theme::blue();
  } else if (alka_active) {
    text = tr("Steering only");
    color = tesla_theme::blue();
  }

  p.setFont(InterFont(48, QFont::Bold));
  p.setPen(color);
  p.drawText(panel.adjusted(0, 24, 0, 0), Qt::AlignTop | Qt::AlignHCenter, text);

  p.setFont(InterFont(120, QFont::Bold));
  p.setPen(is_cruise_set ? tesla_theme::text() : tesla_theme::text_muted());
  p.drawText(panel.adjusted(0, 88, 0, 0), Qt::AlignTop | Qt::AlignHCenter, is_cruise_set ? QString::number(std::nearbyint(set_speed)) : "–");

  p.setFont(InterFont(36));
  p.setPen(tesla_theme::text_muted());
  p.drawText(panel.adjusted(0, 0, 0, -22), Qt::AlignBottom | Qt::AlignHCenter, tr("Set speed"));
}

void HudRenderer::drawCurrentSpeed(QPainter &p, const QRect &surface_rect) {
  p.setPen(tesla_theme::text());
  p.setFont(InterFont(204, QFont::Bold));
  p.drawText(QRect(0, 14, surface_rect.width(), 244), Qt::AlignCenter, QString::number(std::nearbyint(speed)));

  p.setFont(InterFont(48));
  p.drawText(QRect(0, 236, surface_rect.width(), 70), Qt::AlignCenter, is_metric ? tr("km/h") : tr("mph"));
}

// Shown for a few seconds after a change
void HudRenderer::drawPersonality(QPainter &p, const QRect &surface_rect) {
  const QString names[] = {tr("Aggressive"), tr("Standard"), tr("Relaxed")};
  const QRect panel(surface_rect.width() - 40 - 272, surface_rect.height() - 40 - 168, 272, 168);
  p.setPen(Qt::NoPen);
  p.setBrush(QColor(0, 0, 0, 175));
  p.drawRoundedRect(panel, 20, 20);

  p.setFont(InterFont(36));
  p.setPen(tesla_theme::text_muted());
  p.drawText(panel.adjusted(0, 22, 0, 0), Qt::AlignTop | Qt::AlignHCenter, tr("Following"));
  p.setFont(InterFont(60, QFont::Bold));
  p.setPen(tesla_theme::text());
  p.drawText(panel.adjusted(0, 0, 0, -18), Qt::AlignBottom | Qt::AlignHCenter, names[std::clamp(personality, 0, 2)]);
}

// A car in the blind spot, at the side it is on. With the turn signal on, drawTurnSignal() adds the red arrow.
void HudRenderer::drawBlindspot(QPainter &p, const QRect &surface_rect, bool left, bool blinker) {
  const int width = surface_rect.width();
  const int band = 260;
  QLinearGradient bg(left ? 0 : width, 0, left ? band : width - band, 0);
  bg.setColorAt(0, QColor(0xFF, 0xFF, 0x00, 215));
  bg.setColorAt(1, QColor(0xFF, 0xFF, 0x00, 0));
  p.fillRect(left ? 0 : width - band, 0, band, surface_rect.height(), bg);

  if (blinker && show_blinkers) return;

  const int radius = 100;
  const QPoint center(left ? 40 + radius : width - 40 - radius, 520);
  p.setPen(Qt::NoPen);
  p.setBrush(QColor(0xFF, 0xFF, 0x00));
  p.drawEllipse(center, radius, radius);

  // Exclamation mark, heavier than the font can draw it
  p.setBrush(Qt::black);
  p.drawRoundedRect(center.x() - 13, center.y() - 62, 26, 80, 6, 6);
  p.drawRoundedRect(center.x() - 13, center.y() + 36, 26, 26, 6, 6);
}

void HudRenderer::drawTurnSignal(QPainter &p, const QRect &surface_rect, bool left, bool blindspot) {
  constexpr int size = 142;
  const bool any_blindspot = blindspot_left || blindspot_right;
  const int x = surface_rect.width() / 2 - 50 + (blindspot ? (left ? -720 : 720) : 0);
  const int y = any_blindspot ? (surface_rect.height() - size) / 2 : 350;
  const QPixmap &img = blindspot ? blindspot_img[left ? 0 : 1] : signal_imgs[left ? 0 : 1][blink_on ? 0 : 1];
  p.drawPixmap(x, y, size, size, img);
}

#pragma once

#include <eigen3/Eigen/Dense>
#include <memory>
#include <string>

#include <QTimer>
#include <QColor>
#include <QFuture>

#include "cereal/messaging/messaging.h"
#include "common/mat.h"
#include "common/params.h"
#include "common/util.h"
#include "system/hardware/hw.h"
#include "selfdrive/ui/qt/prime_state.h"

const int UI_BORDER_SIZE = 30;
const int UI_HEADER_HEIGHT = 420;

const int UI_FREQ = 20; // Hz
const int BACKLIGHT_OFFROAD = 50;

const Eigen::Matrix3f VIEW_FROM_DEVICE = (Eigen::Matrix3f() <<
  0.0, 1.0, 0.0,
  0.0, 0.0, 1.0,
  1.0, 0.0, 0.0).finished();

const Eigen::Matrix3f FCAM_INTRINSIC_MATRIX = (Eigen::Matrix3f() <<
  2648.0, 0.0, 1928.0 / 2,
  0.0, 2648.0, 1208.0 / 2,
  0.0, 0.0, 1.0).finished();

// tici ecam focal probably wrong? magnification is not consistent across frame
// Need to retrain model before this can be changed
const Eigen::Matrix3f ECAM_INTRINSIC_MATRIX = (Eigen::Matrix3f() <<
  567.0, 0.0, 1928.0 / 2,
  0.0, 567.0, 1208.0 / 2,
  0.0, 0.0, 1.0).finished();

typedef enum UIStatus {
  STATUS_DISENGAGED,
  STATUS_OVERRIDE,
  STATUS_ENGAGED,
  STATUS_WARNING,
  STATUS_ALERT,
  // dpatl {{
  STATUS_ALKA,
  // }} dpatl
} UIStatus;

const QColor bg_colors [] = {
  [STATUS_DISENGAGED] = QColor(0x04, 0x08, 0x12, 0xd8),
  [STATUS_OVERRIDE] = QColor(0x6c, 0x74, 0x82, 0xf1),
  [STATUS_ENGAGED] = QColor(0x7a, 0xae, 0xce, 0xe4),
  // the colours of the alert on the screen
  [STATUS_WARNING] = QColor(0xda, 0x6f, 0x25, 0xf1),
  [STATUS_ALERT] = QColor(0xc9, 0x22, 0x31, 0xf1),
  // dpatl {{
  [STATUS_ALKA] = QColor(0x3d, 0x6b, 0x88, 0xf1),
  // }} dpatl
};

typedef struct UIScene {
  Eigen::Matrix3f view_from_calib = VIEW_FROM_DEVICE;
  Eigen::Matrix3f view_from_wide_calib = VIEW_FROM_DEVICE;
  cereal::PandaState::PandaType pandaType;

  cereal::LongitudinalPersonality personality;
  cereal::LongitudinalPlanTOP::AccelerationPersonality accel_personality;

  float light_sensor = -1;
  bool meter_brightness = false;
  int meter_dimmed_brightness = -1;  // percent, -1 when the instrument cluster isn't dimmed
  bool started, ignition, is_metric, recording_audio, longitudinal_control, alka_active;
  bool selfdrive_lost = false;  // selfdriveState stopped on this drive, so what it last said may not hold
  bool steering_paused = false;  // engaged and moving, but not steering
  uint64_t started_frame;
  bool lite = false;
  bool onroadScreenOff;
  bool blind_spot_left;
  bool blind_spot_right;
  bool driving_personalities_ui_wheel;
  bool experimental_mode;
  bool experimental_mode_via_wheel;
  bool tim_signals;
  bool steering_wheel_car;
  bool turn_signal_left;
  bool turn_signal_right;
  bool wide_cam; 
  int personality_profile;
} UIScene;

class UIState : public QObject {
  Q_OBJECT

public:
  UIState(QObject* parent = 0);
  void updateStatus();
  inline bool engaged() const {
    return scene.started && (*sm)["selfdriveState"].getSelfdriveState().getEnabled();
  }

  std::unique_ptr<SubMaster> sm;
  UIStatus status;
  UIScene scene = {};
  QString language;
  PrimeState *prime_state;

signals:
  void uiUpdate(const UIState &s);
  void offroadTransition(bool offroad);
  void engagedChanged(bool engaged);

private slots:
  void update();

private:
  QTimer *timer;
  bool started_prev = false;
  bool engaged_prev = false;
};

UIState *uiState();

// device management class
class Device : public QObject {
  Q_OBJECT

public:
  Device(QObject *parent = 0);
  bool isAwake() { return awake; }
  void setOffroadBrightness(int brightness) {
    offroad_brightness = std::clamp(brightness, 0, 100);
  }

private:
  bool awake = false;
  int interactive_timeout = 0;
  bool ignition_on = false;

  int offroad_brightness = BACKLIGHT_OFFROAD;
  int last_brightness = 0;
  FirstOrderFilter brightness_filter;
  QFuture<void> brightness_future;

  void updateBrightness(const UIState &s);
  void updateWakefulness(const UIState &s);
  void setAwake(bool on);

signals:
  void displayPowerChanged(bool on);
  void interactiveTimeout();

public slots:
  void resetInteractiveTimeout(int timeout = -1);
  void update(const UIState &s);
};

Device *device();
void ui_update_params(UIState *s);

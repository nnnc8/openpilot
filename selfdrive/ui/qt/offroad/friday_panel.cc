#include "selfdrive/ui/qt/offroad/friday_panel.h"

#include <QJsonDocument>
#include <QJsonObject>

#include "selfdrive/ui/qt/tesla_theme.h"
#include "selfdrive/ui/qt/widgets/scrollview.h"
#include "selfdrive/ui/ui.h"

FridayToggle::FridayToggle(const QString &param, const QString &title, const QString &desc, const QString &icon,
                           const QString &effect, QWidget *parent) : ParamControl(param, title, desc, icon, parent) {
  if (!effect.isEmpty()) {
    QLabel *effect_label = new QLabel(effect);
    effect_label->setObjectName("effect");
    hlayout->insertWidget(hlayout->count() - 1, effect_label);
  }

  note_label = new QLabel;
  note_label->setObjectName("note");
  note_label->setWordWrap(true);
  note_label->setContentsMargins(100, 0, 40, 32);  // lines up with the title
  note_label->setVisible(false);
  static_cast<QVBoxLayout *>(layout())->insertWidget(1, note_label);
}

void FridayToggle::setNote(std::function<QString()> get_note) {
  note_getter = get_note;
}

void FridayToggle::updateNote() {
  const QString note = note_getter ? note_getter() : "";
  note_label->setText(note);
  note_label->setVisible(!note.isEmpty());
}

void FridayToggle::showEvent(QShowEvent *event) {
  ParamControl::showEvent(event);
  updateNote();
}

TimpilotPanel::TimpilotPanel(QWidget *parent) : QWidget(parent) {
  main_layout = new QStackedLayout(this);

  QWidget *home = new QWidget(this);
  QVBoxLayout *home_layout = new QVBoxLayout(home);
  home_layout->setContentsMargins(0, 10, 0, 0);
  home_layout->setSpacing(10);

  tabs = new QButtonGroup(this);
  tabs_layout = new QHBoxLayout;
  tabs_layout->setSpacing(48);
  home_layout->addLayout(tabs_layout);
  groups = new QStackedWidget(this);
  home_layout->addWidget(groups, 1);
  main_layout->addWidget(home);
  QObject::connect(tabs, QOverload<int>::of(&QButtonGroup::buttonClicked), groups, &QStackedWidget::setCurrentIndex);

  const QString next_start = tr("From the next start");
  auto stock_long_note = [] {
    return Params().getBool("toyota_stock_long") ? tr("No effect while the factory cruise control is used") : QString();
  };

  // Steering
  FridayToggle *always_on_lateral = addToggle("dp_atl", tr("Lateral Controls Always On"),
    tr("Keeps steering while cruise control is ready, also after you brake. It pauses at a standstill and in reverse."),
    "../assets/icons/friday_lateral.svg", next_start);

  FridayToggle *nnff = addToggle("NNFF", tr("NNFF Torque Control"),
    tr("Steers with Twilsonco's neural network instead of the new steering controller. Changing this clears what was learned about the steering and restarts openpilot if the car is on."),
    "../assets/icons/friday_nnff.svg", tr("Restarts openpilot"));
  nnff->setNote([] {
    return Params().getBool("NNFF") ? tr("The new steering controller is not used while this is on") : QString();
  });
  // what was learned with one controller doesn't fit the other one
  QObject::connect(nnff, &ParamControl::toggleFlipped, [=](bool state) {
    Params params;
    params.remove("LiveTorqueParameters");
    params.remove("LiveDelay");
    params.putBool("OnroadCycleRequested", true);
  });
  QObject::connect(uiState(), &UIState::engagedChanged, [nnff](bool engaged) {
    nnff->setEnabled(!engaged);
  });

  FridayToggle *lane_change = addToggle("NudgelessLaneChange", tr("Blinker Lane Change"),
    tr("On: changes lanes half a second after you signal. Off: you also need to nudge the steering wheel.<br>"
       "Works above 32 km/h, or above 64 km/h with Lateral Controls Always On. Check the lane yourself first."),
    "../assets/icons/friday_lane_change.svg", next_start);

  FridayToggle *road_edge = addToggle("road_edge_detection", tr("Edge Detection During Lane Changes"),
    tr("Holds the lane change when the camera sees a road edge on that side. The screen then shows the blind spot warning."),
    "../assets/icons/friday_edge.svg", next_start);

  FridayToggle *blinker_pause = addToggle("BlinkerPauseSteering", tr("Pause Steering for Turns"),
    tr("Releases the steering for a turn when you signal below 40 km/h, or below 28 km/h without Lateral Controls Always On. In a curve it waits until you hold the wheel. Steers again a second after the signal is off."),
    "../assets/icons/friday_lateral.svg", next_start);

  FridayToggle *button_pause = addToggle("LkasButtonPause", tr("Pause Steering with the Lane Keeping Button"),
    tr("Press the lane keeping button on the steering wheel to release the steering, and press it again to resume. Speed control is not affected. Every drive starts with the steering on."),
    "../assets/icons/friday_lateral.svg", next_start);

  FridayToggle *early_steer_cut = addToggle("EarlySteerCut", tr("Steering Fault Protection"),
    tr("Toyota's steering can cut out for a while when the wheel turns quickly for too long. This lets go for a split second at a lower turning speed to avoid that."),
    "../assets/icons/friday_lateral.svg", next_start);

  FridayToggle *speed_aware = addToggle("SpeedAwareSteering", tr("Steering While Speeding Up or Braking"),
    tr("In a curve, the wheel turns less short of what is needed while you speed up, and less too far while you brake. Mostly noticeable at low speed. Makes no difference at a steady speed. Braking in a curve turns a little less than with this off, so keep your hands on the wheel."),
    "../assets/icons/friday_lateral.svg", next_start);
  speed_aware->setNote([] {
    return Params().getBool("NNFF") ? tr("Has no effect while NNFF Torque Control is on") : QString();
  });

  FridayToggle *model_first = addToggle("DrivingModelFirst", tr("Driving Model First"),
    tr("The graphics chip runs one model at a time. This lets the driving model go first and watches the driver after it, so the wheel may react a few thousandths of a second sooner. Watching the driver is about 0.03 seconds later."),
    "../assets/icons/friday_lateral.svg", next_start);

  // CAMERA_RIGHT_OF_CENTER in modeld.py. Only to the right, because the other way would bring the car closer to oncoming traffic
  auto camera_right = new ButtonParamControl("CameraRightOfCenter", tr("Camera Right of Center"),
    tr("The camera is kept in the middle of the lane, so the car drives too far left when this device is mounted right of the car's center. "
       "Measure how far, and pick the closest: the car then moves that much to the right. "
       "Set this back to none if you move the device to the center. Takes effect from the next start."),
    "../assets/icons/friday_lateral.svg", {tr("None"), tr("5 cm"), tr("10 cm"), tr("15 cm"), tr("20 cm"), tr("25 cm")}, 150);

  // Following and braking
  FridayToggle *stock_long = addToggle("toyota_stock_long", tr("Use Toyota Stock Longitudinal Control"),
    tr("Toyota's own cruise control does the accelerating and braking, and openpilot only steers. Experimental mode and the driving and acceleration personalities have no effect then."),
    "../assets/icons/friday_toyota_stock.svg", next_start);

  FridayToggle *dynamic_follow = addToggle("Dynamic_Follow", tr("Dynamic Distance Adjustment"),
    tr("The following time changes with your speed:<br>"
       "Aggressive: 0.95 to 1.1 seconds<br>Standard: 1.2 to 1.35 seconds<br>Relaxed: 1.55 to 1.9 seconds"),
    "../assets/icons/friday_dynamic_follow.svg", next_start);
  dynamic_follow->setNote(stock_long_note);

  FridayToggle *high_speed_gap = addToggle("HighSpeedGap", tr("Longer Gap at High Speed"),
    tr("Above 50 km/h the aggressive personality keeps a longer distance, about 42 meters at 100 km/h instead of 35. Only works with Dynamic Distance Adjustment on and the aggressive personality."),
    "../assets/icons/friday_dynamic_follow.svg", next_start);
  high_speed_gap->setNote([=] {
    return !Params().getBool("Dynamic_Follow") ? tr("Has no effect while Dynamic Distance Adjustment is off") : stock_long_note();
  });

  FridayToggle *early_lead_braking = addToggle("EarlyLeadBraking", tr("Brake Early with the Car Ahead"),
    tr("Above 36 km/h, starts slowing down gently as soon as the radar sees the car ahead brake, before the gap shrinks."),
    "../assets/icons/friday_follow.svg", next_start);
  early_lead_braking->setNote(stock_long_note);

  FridayToggle *coast_mode = addToggle("CoastMode", tr("Coasting Mode"),
    tr("Above 54 km/h, small speed corrections are done without the brakes. On a free road the car also rolls on downhill, up to about 5 km/h over the set speed. It ends at once for a car ahead."),
    "../assets/icons/friday_dynamic_follow.svg", next_start);
  coast_mode->setNote(stock_long_note);

  FridayToggle *smooth_stops = addToggle("SmoothStops", tr("Smooth Stops"),
    tr("Eases off the brake in the final moments of a stop for a gentle landing. Planned braking is never softened."),
    "../assets/icons/friday_brake_hold.svg");
  smooth_stops->setNote(stock_long_note);

  FridayToggle *vision_turns = addToggle("SmartCruiseControlVision", tr("Vision Based Turn Control"),
    tr("Slows down for the turns that the camera sees ahead."),
    "../assets/icons/friday_vision_turn.svg");
  vision_turns->setNote(stock_long_note);

  FridayToggle *brake_hold = addToggle("AleSato_AutomaticBrakeHold", tr("Automatic Brake Hold"),
    tr("Holds the brakes after you have stopped for about a second, so you can release the pedal. Press the accelerator to drive off. Doesn't work while openpilot is engaged, or on steep downhills."),
    "../assets/icons/friday_brake_hold.svg", next_start);

  FridayToggle *brake_hold_guarded = addToggle("BrakeHoldGuarded", tr("Brake Hold: Fewer Accidental Activations"),
    tr("Waits after reverse or park until you have gone faster than 15 km/h, and only comes on by itself while your foot is on the brake. To let go, take your foot off for at least 0.3 seconds and press the brake again."),
    "../assets/icons/friday_brake_hold.svg", next_start);
  brake_hold_guarded->setNote([] {
    if (!Params().getBool("AleSato_AutomaticBrakeHold")) return tr("No effect while Automatic Brake Hold is off");
    return Params().getBool("BrakeHoldOnPress") ? tr("No effect while Press Harder to Activate is on") : QString();
  });

  FridayToggle *brake_hold_on_press = addToggle("BrakeHoldOnPress", tr("Brake Hold: Press Harder to Activate"),
    tr("Only holds the brakes when you press the pedal harder once you have stopped. To let go, take your foot off for at least 0.3 seconds and press the brake again. If you don't hear the sound, the car isn't held and rolls when you release the pedal."),
    "../assets/icons/friday_brake_hold.svg", next_start);
  brake_hold_on_press->setNote([] {
    return Params().getBool("AleSato_AutomaticBrakeHold") ? QString() : tr("No effect while Automatic Brake Hold is off");
  });

  FridayToggle *speed_steps = addToggle("ReverseAccChange", tr("ACC +/-: Long Press Reverse"),
    tr("On: the +/- buttons change the set speed in larger steps.<br>Off: 1 for a short press, 5 for a long press."),
    "../assets/icons/friday_acc_reverse.svg", next_start);
  speed_steps->setNote(stock_long_note);

  // Alerts and other settings
  FridayToggle *lead_departure = addToggle("LeadDepartureAlert", tr("Lead Departure Alert"),
    tr("Plays a sound when you have stopped and the car ahead drives off. It never moves the car. Check the traffic light and the road yourself."),
    "../assets/icons/friday_follow.svg", next_start);

  FridayToggle *green_light = addToggle("GreenLightAlert", tr("Green Light Alert"),
    tr("Plays a sound when you are first in line and the driving model no longer sees a reason to wait. It can't read the light itself, so it can be wrong or stay silent. It never moves the car. Check the traffic light and the road yourself."),
    "../assets/icons/friday_follow.svg", next_start);

  FridayToggle *dash_chime = addToggle("DashChime", tr("Reminders from the Instrument Cluster"),
    tr("Short reminders beep from the car instead of this device. Repeating and urgent warnings, and engaging and disengaging, still sound here."),
    "../assets/icons/friday_quiet.svg", next_start);

  FridayToggle *cluster_steering = addToggle("ClusterSteeringStatus", tr("Steering Status in the Instrument Cluster"),
    tr("The lane icon in the instrument cluster turns green once this device has steered for a second, and white as soon as it stops. If this device crashes, it can take a few seconds to turn white. Keep your hands on the wheel, also while it's green."),
    "../assets/icons/friday_lateral.svg", next_start);

  FridayToggle *assist_loss = addToggle("AssistLossWarning", tr("Warn When the Assistance Stops"),
    tr("Also without cruise control, sounds an alarm when the steering stops because of a fault in the car or in this device, or when the brake hold lets go by itself. Beeps a few times when this device gets too hot, because the steering and the brake hold may stop, or when a program stops, because the steering may get worse. There may be no second warning when it does stop. For the steering, the instrument cluster can also ask you to hold the wheel."),
    "../assets/icons/friday_quiet.svg", next_start);

  FridayToggle *distance_bookmark = addToggle("DistanceButtonBookmark", tr("Mark This Moment with the Distance Button"),
    tr("While cruise control is off, press the distance button on the steering wheel to keep the recording of this moment. A sound confirms it. The button then only changes the driving personality and experimental mode while cruise control is on."),
    "../assets/icons/friday_follow.svg", next_start);

  const QString tire_check_desc = tr("Records on every drive at which angle the steering wheel is when you drive straight, and how much faster or slower the wheels turn than the GPS speed. After a few drives it tells you in park when they are very different from usual, for example after a deep pothole or a curb. It also does that after new tires, a wheel alignment or remounting this device, which is normal. It can't measure the tire pressure: watch the car's own warning light for that.");
  FridayToggle *tire_check = addToggle("TireAlignmentCheck", tr("Tire and Alignment Check"), tire_check_desc, "../assets/icons/friday_car_select.svg", next_start);
  // written by tire_check.py
  auto tire_check_data = [](const QString &key) {
    return QJsonDocument::fromJson(QByteArray::fromStdString(Params().get("TireAlignmentData"))).object()[key].toString();
  };
  tire_check->setNote([=] { return tire_check_data("change_text"); });
  QObject::connect(tire_check, &AbstractControl::showDescriptionEvent, [=] {
    const QString latest = tire_check_data("text");
    tire_check->setDescription(latest.isEmpty() ? tire_check_desc : tire_check_desc + "<br>" + tr("Last drive:") + " " + latest);
  });

  FridayToggle *auto_lock = addToggle("AutoLockDoors", tr("Lock the Doors When You Leave"),
    tr("In park with the car on, locks the doors when you have got out, all doors are closed and the car sounds its warning because the key is gone. If this device doesn't hear that it won't lock, so check the doors before you leave. It also locks with other people inside. Never leave a child in the car."),
    "../assets/icons/friday_car_select.svg", next_start);

  FridayToggle *meter_brightness = addToggle("MeterBrightness", tr("Dim the Screen with the Instrument Cluster"),
    tr("Dims this screen right away when the headlights dim the instrument cluster, following its brightness dial."),
    "../assets/icons/friday_screen.svg", next_start);

  FridayToggle *quiet = addToggle("QuietDrive", tr("Quiet Drive"),
    tr("Mutes the sounds for engaging and disengaging. All warnings still sound."),
    "../assets/icons/friday_quiet.svg", next_start);

  FridayToggle *screen_off = addToggle("OnroadScreenOff", tr("Driving Screen Off"),
    tr("Turns the screen off while driving. It turns back on when you touch it or when there is a warning."),
    "../assets/icons/friday_screen.svg");

  auto car_name = [] {
    const QString car = QString::fromStdString(Params().get("CarModel"));
    return car.isEmpty() || car == "[-Not selected-]" ? tr("Automatic") : car;
  };
  ButtonControl *car = new ButtonControl(tr("Car"), tr("Change"),
    tr("Leave this on automatic unless the car isn't recognized."), "../assets/icons/friday_car_select.svg", this);
  car->setValue(car_name());
  ForceCarRecognition *car_list = new ForceCarRecognition(this);
  main_layout->addWidget(car_list);
  QObject::connect(car, &ButtonControl::clicked, [=] { main_layout->setCurrentWidget(car_list); });
  QObject::connect(car_list, &ForceCarRecognition::backPress, [=] { main_layout->setCurrentWidget(home); });
  QObject::connect(car_list, &ForceCarRecognition::selectedCar, [=] {
    car->setValue(car_name());
    main_layout->setCurrentWidget(home);
  });

  addGroup(tr("Steering"), {always_on_lateral, nnff, lane_change, road_edge, blinker_pause, button_pause, early_steer_cut, speed_aware, model_first, camera_right});
  addGroup(tr("Following and braking"), {stock_long, dynamic_follow, high_speed_gap, early_lead_braking, coast_mode, smooth_stops, vision_turns, brake_hold, brake_hold_guarded, brake_hold_on_press, speed_steps},
           tr("The driving and acceleration personalities are in Toggles."));
  addGroup(tr("Alerts and other"), {cluster_steering, assist_loss, lead_departure, green_light, dash_chime, distance_bookmark, tire_check, quiet, meter_brightness, screen_off, auto_lock, car});
  tabs_layout->addStretch(1);
  tabs->button(0)->setChecked(true);

  setStyleSheet(QString(R"(
    #tab {
      min-height: 112px;
      padding: 0 16px;
      font-size: 48px;
      color: %2;
      border: none;
      border-bottom: 4px solid transparent;
    }
    #tab:checked {
      color: %1;
      border-bottom: 4px solid %3;
    }
    #effect, #hint {
      font-size: 36px;
      color: %2;
    }
    #note {
      font-size: 36px;
      color: %4;
    }
    #backBtn {
      font-size: 48px;
      padding: 16px 24px;
      border: none;
      border-radius: 16px;
      color: %1;
      background-color: %5;
    }
    QStackedWidget {
      border: none;
    }
  )").arg(tesla_theme::text().name(), tesla_theme::text_muted().name(), tesla_theme::accent().name(), tesla_theme::warning_yellow().name(), tesla_theme::panel_hover().name()));
}

FridayToggle *TimpilotPanel::addToggle(const QString &param, const QString &title, const QString &desc, const QString &icon, const QString &effect) {
  FridayToggle *toggle = new FridayToggle(param, title, desc, icon, effect, this);
  // one setting can change whether another one does anything
  QObject::connect(toggle, &ParamControl::toggleFlipped, this, &TimpilotPanel::updateNotes);
  toggles.push_back(toggle);
  return toggle;
}

void TimpilotPanel::addGroup(const QString &title, const QList<QWidget *> &rows, const QString &hint) {
  QPushButton *tab = new QPushButton(title);
  tab->setObjectName("tab");
  tab->setCheckable(true);
  tabs->addButton(tab, groups->count());
  tabs_layout->addWidget(tab);

  ListWidget *list = new ListWidget(this);
  for (QWidget *row : rows) {
    list->addItem(row);
  }
  if (!hint.isEmpty()) {
    QLabel *hint_label = new QLabel(hint);
    hint_label->setObjectName("hint");
    hint_label->setContentsMargins(0, 10, 0, 20);
    list->addItem(hint_label);
  }
  groups->addWidget(new ScrollView(list, this));
}

void TimpilotPanel::updateNotes() {
  for (FridayToggle *toggle : toggles) {
    toggle->updateNote();
  }
}

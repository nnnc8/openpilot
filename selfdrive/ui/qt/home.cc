#include "selfdrive/ui/qt/home.h"

#include <QDateTime>
#include <QHBoxLayout>
#include <QMouseEvent>
#include <QPainter>
#include <QRegularExpression>
#include <QVBoxLayout>

#include "selfdrive/ui/qt/journey_recorder.h"
#include "selfdrive/ui/qt/offroad/journey_board.h"
#include "selfdrive/ui/qt/tesla_theme.h"
#include "selfdrive/ui/qt/util.h"
#include "selfdrive/ui/qt/widgets/myqrcodes.h"

namespace {

const int UTC_OFFSET = 8 * 3600;  // the device's own clock setting is UTC

// what is running, and when it was last changed
QString build_description(Params &params) {
  QStringList parts;
  const QString branch = QString::fromStdString(params.get("GitBranch"));
  const QString commit = QString::fromStdString(params.get("GitCommit")).left(7);
  if (!branch.isEmpty()) parts << branch;
  if (!commit.isEmpty()) parts << commit;

  // seconds since epoch, followed by the same time as text
  const auto timestamp = QRegularExpression("\\d{9,}").match(QString::fromStdString(params.get("GitCommitDate")));
  if (timestamp.hasMatch()) {
    parts << QDateTime::fromSecsSinceEpoch(timestamp.captured().toLongLong(), Qt::OffsetFromUTC, UTC_OFFSET).toString("yyyy/M/d");
  }
  return parts.join("  ·  ");
}

QString text_style(int size, const QColor &color) {
  return QString("font-size: %1px; color: %2;").arg(size).arg(color.name());
}

// looks like plain text until it's touched
QString pressable_style(const QString &selector) {
  return QString(R"(
    %1 { background-color: transparent; border: none; border-radius: 16px; }
    %1:pressed { background-color: %2; }
  )").arg(selector, tesla_theme::panel_hover().name());
}

}  // namespace

// HomeWindow: the container for the offroad and onroad UIs

HomeWindow::HomeWindow(QWidget* parent) : QWidget(parent) {
  QHBoxLayout *main_layout = new QHBoxLayout(this);
  main_layout->setMargin(0);
  main_layout->setSpacing(0);

  sidebar = new Sidebar(this);
  main_layout->addWidget(sidebar);
  QObject::connect(sidebar, &Sidebar::openSettings, this, &HomeWindow::openSettings);

  slayout = new QStackedLayout();
  main_layout->addLayout(slayout);

  home = new OffroadHome(this);
  QObject::connect(home, &OffroadHome::openSettings, this, &HomeWindow::openSettings);
  slayout->addWidget(home);

  onroad = new OnroadWindow(this);
  slayout->addWidget(onroad);

  body = new BodyWindow(this);
  slayout->addWidget(body);

  driver_view = new DriverViewWindow(this);
  connect(driver_view, &DriverViewWindow::done, [=] {
    showDriverView(false);
  });
  slayout->addWidget(driver_view);
  setAttribute(Qt::WA_NoSystemBackground);
  QObject::connect(uiState(), &UIState::uiUpdate, this, &HomeWindow::updateState);
  QObject::connect(uiState(), &UIState::offroadTransition, this, &HomeWindow::offroadTransition);
  QObject::connect(uiState(), &UIState::offroadTransition, sidebar, &Sidebar::offroadTransition);
}

void HomeWindow::showSidebar(bool show) {
  sidebar->setVisible(show);
}

void HomeWindow::updateState(const UIState &s) {
  const SubMaster &sm = *(s.sm);

  // switch to the generic robot UI
  if (onroad->isVisible() && !body->isEnabled() && sm["carParams"].getCarParams().getNotCar()) {
    body->setEnabled(true);
    slayout->setCurrentWidget(body);
  }
}

void HomeWindow::offroadTransition(bool offroad) {
  body->setEnabled(false);
  sidebar->setVisible(offroad);
  if (offroad) {
    slayout->setCurrentWidget(home);
  } else {
    slayout->setCurrentWidget(onroad);
  }
}

void HomeWindow::showDriverView(bool show) {
  if (show) {
    emit closeSettings();
    slayout->setCurrentWidget(driver_view);
  } else {
    slayout->setCurrentWidget(home);
  }
  sidebar->setVisible(show == false);
}

void HomeWindow::mousePressEvent(QMouseEvent* e) {
  // Handle sidebar collapsing
  if ((onroad->isVisible() || body->isVisible()) && (!sidebar->isVisible() || e->x() > sidebar->width())) {
    sidebar->setVisible(!sidebar->isVisible());
  }
}

void HomeWindow::mouseDoubleClickEvent(QMouseEvent* e) {
  HomeWindow::mousePressEvent(e);
  const SubMaster &sm = *(uiState()->sm);
  if (sm["carParams"].getCarParams().getNotCar()) {
    if (onroad->isVisible()) {
      slayout->setCurrentWidget(body);
    } else if (body->isVisible()) {
      slayout->setCurrentWidget(onroad);
    }
    showSidebar(false);
  }
}

// HomeItem

HomeItem::HomeItem(const QString &title, QWidget *parent) : QPushButton(parent) {
  setFixedHeight(170);
  setSizePolicy(QSizePolicy::Expanding, QSizePolicy::Fixed);
  setStyleSheet(pressable_style("HomeItem"));

  QVBoxLayout *layout = new QVBoxLayout(this);
  layout->setContentsMargins(24, 24, 24, 24);
  layout->setSpacing(10);
  QLabel *title_label = new QLabel(title);
  title_label->setStyleSheet(text_style(36, tesla_theme::text_muted()));
  layout->addWidget(title_label);
  value = new ElidedLabel();
  value->setStyleSheet(text_style(44, tesla_theme::text()));
  value->setAttribute(Qt::WA_TransparentForMouseEvents);  // it doesn't pass on the release
  layout->addWidget(value);
}

// OffroadHome: the offroad home page

OffroadHome::OffroadHome(QWidget* parent) : QFrame(parent) {
  background_img = loadPixmap("../assets/images/dsf_home.png");

  QVBoxLayout* main_layout = new QVBoxLayout(this);
  main_layout->setContentsMargins(56, 40, 56, 32);

  // top header
  QHBoxLayout* header_layout = new QHBoxLayout();
  header_layout->setContentsMargins(0, 0, 0, 0);
  header_layout->setSpacing(16);

  update_notif = new QPushButton(tr("UPDATE"));
  update_notif->setVisible(false);
  update_notif->setStyleSheet(tesla_theme::css(R"(
    QPushButton {
      background-color: @accent;
      border: none;
      border-radius: 16px;
      color: @on_accent;
      font-size: 36px;
      padding: 16px 32px;
    }
    QPushButton:pressed { background-color: @accent_pressed; }
  )"));
  QObject::connect(update_notif, &QPushButton::clicked, [=]() { center_layout->setCurrentIndex(1); });
  header_layout->addWidget(update_notif, 0, Qt::AlignHCenter | Qt::AlignLeft);

  alert_notif = new QPushButton();
  alert_notif->setVisible(false);
  alert_notif->setStyleSheet(tesla_theme::css(R"(
    QPushButton {
      background-color: @danger_fill;
      border: none;
      border-radius: 16px;
      color: @text;
      font-size: 36px;
      padding: 16px 32px;
    }
    QPushButton:pressed { background-color: @danger_fill; }
  )"));
  QObject::connect(alert_notif, &QPushButton::clicked, [=] { center_layout->setCurrentIndex(2); });
  header_layout->addWidget(alert_notif, 0, Qt::AlignHCenter | Qt::AlignLeft);

  version = new ElidedLabel();
  version->setAlignment(Qt::AlignRight | Qt::AlignVCenter);
  header_layout->addWidget(version, 1);

  // the notifications don't move the rest of the page
  QWidget *header = new QWidget();
  header->setLayout(header_layout);
  header->setFixedHeight(80);
  main_layout->addWidget(header);

  // main content
  main_layout->addSpacing(25);
  center_layout = new QStackedLayout();

  center_layout->addWidget(createSummary());

  // add update & alerts widgets
  update_widget = new UpdateAlert();
  QObject::connect(update_widget, &UpdateAlert::dismiss, [=]() { center_layout->setCurrentIndex(0); });
  center_layout->addWidget(update_widget);
  alerts_widget = new OffroadAlert();
  QObject::connect(alerts_widget, &OffroadAlert::dismiss, [=]() { center_layout->setCurrentIndex(0); });
  center_layout->addWidget(alerts_widget);

  main_layout->addLayout(center_layout, 1);

  // set up refresh timer
  timer = new QTimer(this);
  timer->callOnTimeout(this, &OffroadHome::refresh);

  setStyleSheet(tesla_theme::css(R"(
    * {
      color: @text;
    }
    OffroadHome > QPushButton {
      padding: 15px 30px;
      border-radius: 16px;
      font-size: 36px;
    }
  )"));
  version->setStyleSheet(text_style(36, tesla_theme::text_muted()));
}

void OffroadHome::paintEvent(QPaintEvent *event) {
  QPainter p(this);
  p.fillRect(event->rect(), tesla_theme::background());
  if (center_layout->currentIndex() == 0) {
    // the image fills the screen, and the sidebar covers its left side
    p.drawPixmap(width() - background_img.width(), 0, background_img);
  }
}

QWidget *OffroadHome::createSummary() {
  QWidget *summary = new QWidget(this);
  QVBoxLayout *layout = new QVBoxLayout(summary);
  layout->setContentsMargins(0, 0, 0, 0);
  layout->setSpacing(0);

  // last trip
  trip_button = new QPushButton();
  trip_button->setObjectName("trip");
  trip_button->setStyleSheet(pressable_style("#trip"));
  QObject::connect(trip_button, &QPushButton::clicked, [=]() { emit openSettings(0, "Journey BoardPanel"); });
  QVBoxLayout *trip_layout = new QVBoxLayout(trip_button);
  trip_layout->setContentsMargins(24, 32, 24, 32);
  trip_view = new JourneyTripView(156);
  trip_layout->addWidget(trip_view);
  trip_button->setFixedHeight(520);

  no_trip = new QLabel("開車超過 100 公尺後，這裡會顯示上一趟旅程。");
  no_trip->setAlignment(Qt::AlignCenter);
  no_trip->setStyleSheet(text_style(44, tesla_theme::text_muted()));

  layout->addStretch(1);
  layout->addWidget(trip_button);
  layout->addWidget(no_trip);
  layout->addStretch(1);

  QFrame *line = new QFrame();
  line->setFixedHeight(1);
  line->setStyleSheet("background-color: rgba(255, 255, 255, 28);");
  layout->addWidget(line);
  layout->addSpacing(20);

  QHBoxLayout *items = new QHBoxLayout();
  items->setSpacing(24);
  model_item = new HomeItem("駕駛模型");
  QObject::connect(model_item, &QPushButton::clicked, [=]() { emit openSettings(0, "SoftwarePanel"); });
  mode_item = new HomeItem("駕駛模式");
  QObject::connect(mode_item, &QPushButton::clicked, [=]() { emit openSettings(2, "ExperimentalMode"); });
  HomeItem *footage_item = new HomeItem("行車紀錄");
  footage_item->setValue("用手機看");
  QObject::connect(footage_item, &QPushButton::clicked, [=]() {
    MyFootagePopup popup(this);
    popup.exec();
  });
  for (HomeItem *item : {model_item, mode_item, footage_item}) {
    items->addWidget(item, 1);
  }
  layout->addLayout(items);
  return summary;
}

void OffroadHome::showEvent(QShowEvent *event) {
  refresh();
  timer->start(10 * 1000);
}

void OffroadHome::hideEvent(QHideEvent *event) {
  timer->stop();
}

void OffroadHome::refreshTrip() {
  // the recorder can still be about to finish the trip when this page appears
  auto trip = journeyRecorder()->currentTrip();
  if (!trip && !journeyRecorder()->trips().empty()) {
    trip = journeyRecorder()->trips().back();
  }
  trip_button->setVisible(trip.has_value());
  no_trip->setVisible(!trip);
  if (trip) trip_view->setTrip(*trip, false);
}

void OffroadHome::refresh() {
  version->setText(build_description(params));
  refreshTrip();
  const QString model = QString::fromStdString(params.get("DrivingModelNameV5"));
  if (model.endsWith("failed to load)")) {  // update_model_name() in modeld.py
    model_item->setValue("載入失敗，改用內建");
  } else {
    model_item->setValue(model.isEmpty() ? "內建" : model);
  }
  mode_item->setValue(params.getBool("ExperimentalMode") ? "實驗模式" : "一般模式");

  bool updateAvailable = update_widget->refresh();
  int alerts = alerts_widget->refresh();

  // pop-up new notification
  int idx = center_layout->currentIndex();
  if (!updateAvailable && !alerts) {
    idx = 0;
  } else if (updateAvailable && (!update_notif->isVisible() || (!alerts && idx == 2))) {
    idx = 1;
  } else if (alerts && (!alert_notif->isVisible() || (!updateAvailable && idx == 1))) {
    idx = 2;
  }
  center_layout->setCurrentIndex(idx);

  update_notif->setVisible(updateAvailable);
  alert_notif->setVisible(alerts);
  if (alerts) {
    alert_notif->setText(QString::number(alerts) + (alerts > 1 ? tr(" ALERTS") : tr(" ALERT")));
  }
}

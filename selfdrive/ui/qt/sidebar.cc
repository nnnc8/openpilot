#include "selfdrive/ui/qt/sidebar.h"

#include <QMouseEvent>
#include <QPainter>

#include "selfdrive/ui/qt/tesla_theme.h"
#include "selfdrive/ui/qt/util.h"

namespace {

const int MARGIN = 40;

void drawButton(QPainter &p, const QRect &r, const QPixmap &icon, const QColor &color) {
  p.setPen(Qt::NoPen);
  p.setBrush(color);
  p.drawRoundedRect(r, 20, 20);
  p.drawPixmap(r.center().x() - icon.width() / 2, r.center().y() - icon.height() / 2, icon);
}

}  // namespace

// A normal state is plain text. Anything else gets a color and a dot.
void Sidebar::drawMetric(QPainter &p, const ItemStatus &status, int y) {
  const bool normal = status.second == good_color;
  const int width = this->width() - 2 * MARGIN;

  p.setFont(InterFont(36));
  p.setPen(tesla_theme::text_muted());
  p.drawText(QRect(MARGIN, y, width, 48), Qt::AlignLeft | Qt::AlignVCenter, status.first.first);
  if (!normal) {
    p.setPen(Qt::NoPen);
    p.setBrush(status.second);
    p.drawEllipse(QPoint(this->width() - MARGIN - 10, y + 24), 10, 10);
  }

  p.setFont(InterFont(48));
  p.setPen(normal ? tesla_theme::text() : status.second);
  p.drawText(QRect(MARGIN, y + 48, width, 60), Qt::AlignLeft | Qt::AlignVCenter, status.first.second);
}

Sidebar::Sidebar(QWidget *parent) : QFrame(parent), onroad(false), recording_audio(false), flag_pressed(false), settings_pressed(false), mic_indicator_pressed(false) {
  flag_img = loadPixmap("../assets/icons/friday_bookmark.svg", QSize(64, 64));
  settings_img = loadPixmap("../assets/icons/friday_settings.svg", QSize(64, 64));
  mic_img = loadPixmap("../assets/icons/microphone.png", QSize(36, 36));
  logo_img = loadPixmap("../assets/icons/dsf_logo.svg", QSize(84, 84));
  link_img = loadPixmap("../assets/icons/link.png", QSize(48, 48));

  connect(this, &Sidebar::valueChanged, [=] { update(); });

  setAttribute(Qt::WA_OpaquePaintEvent);
  setSizePolicy(QSizePolicy::Fixed, QSizePolicy::Expanding);
  setFixedWidth(300);

  QObject::connect(uiState(), &UIState::uiUpdate, this, &Sidebar::updateState);

  pm = std::make_unique<PubMaster>(std::vector<const char*>{"bookmarkButton"});
}

void Sidebar::mousePressEvent(QMouseEvent *event) {
  if (onroad && home_btn.contains(event->pos())) {
    flag_pressed = true;
    update();
  } else if (settings_btn.contains(event->pos())) {
    settings_pressed = true;
    update();
  } else if (recording_audio && mic_indicator_btn.contains(event->pos())) {
    mic_indicator_pressed = true;
    update();
  }
}

void Sidebar::mouseReleaseEvent(QMouseEvent *event) {
  if (flag_pressed || settings_pressed || mic_indicator_pressed) {
    flag_pressed = settings_pressed = mic_indicator_pressed = false;
    update();
  }
  if (onroad && home_btn.contains(event->pos())) {
    MessageBuilder msg;
    msg.initEvent().initBookmarkButton();
    pm->send("bookmarkButton", msg);
  } else if (settings_btn.contains(event->pos())) {
    emit openSettings();
  } else if (recording_audio && mic_indicator_btn.contains(event->pos())) {
    emit openSettings(2, "RecordAudio");
  }
}

void Sidebar::offroadTransition(bool offroad) {
  onroad = !offroad;
  update();
}

void Sidebar::updateState(const UIState &s) {
  if (!isVisible()) return;

  auto &sm = *(s.sm);

  networking = networking ? networking : window()->findChild<Networking *>("");
  bool tethering_on = networking && networking->wifi->tethering_on;
  auto deviceState = sm["deviceState"].getDeviceState();
  setProperty("netType", tethering_on ? "Hotspot": network_type[deviceState.getNetworkType()]);
  int strength = tethering_on ? 4 : (int)deviceState.getNetworkStrength();
  setProperty("netStrength", strength > 0 ? strength + 1 : 0);
  setProperty("wifiAddr", deviceState.getWifiIpAddress().cStr());

  ItemStatus connectStatus;
  auto last_ping = deviceState.getLastAthenaPingTime();
  if (last_ping == 0) {
    connectStatus = ItemStatus{{tr("CONNECT"), tr("OFFLINE")}, warning_color};
  } else {
    connectStatus = nanos_since_boot() - last_ping < 80e9
                        ? ItemStatus{{tr("CONNECT"), tr("ONLINE")}, good_color}
                        : ItemStatus{{tr("CONNECT"), tr("ERROR")}, danger_color};
  }
  setProperty("connectStatus", QVariant::fromValue(connectStatus));

  int temp = (int)deviceState.getMaxTempC();
  QString good_disp = QString::number(temp) + "°C";
  ItemStatus tempStatus = {{tr("TEMP"), good_disp.toUtf8().data()}, danger_color};
  auto ts = deviceState.getThermalStatus();
  if (ts == cereal::DeviceState::ThermalStatus::GREEN) {
    tempStatus = {{tr("TEMP"), good_disp.toUtf8().data()}, good_color};
  } else if (ts == cereal::DeviceState::ThermalStatus::YELLOW) {
    tempStatus = {{tr("TEMP"), good_disp.toUtf8().data()}, warning_color};
  }
  setProperty("tempStatus", QVariant::fromValue(tempStatus));

  ItemStatus pandaStatus = {{tr("VEHICLE"), tr("ONLINE")}, good_color};
  if (s.scene.pandaType == cereal::PandaState::PandaType::UNKNOWN) {
    pandaStatus = {{tr("VEHICLE"), tr("OFFLINE")}, danger_color};
  }
  setProperty("pandaStatus", QVariant::fromValue(pandaStatus));

  setProperty("recordingAudio", s.scene.recording_audio);
}

void Sidebar::paintEvent(QPaintEvent *event) {
  QPainter p(this);
  p.setRenderHint(QPainter::Antialiasing);
  p.fillRect(rect(), tesla_theme::background());

  // buttons
  drawButton(p, settings_btn, settings_img, settings_pressed ? tesla_theme::panel_pressed() : tesla_theme::panel_hover());
  if (onroad) {
    drawButton(p, home_btn, flag_img, flag_pressed ? tesla_theme::panel_pressed() : tesla_theme::panel_hover());
  }

  // network
  p.setPen(Qt::NoPen);
  for (int i = 0; i < 5; ++i) {
    p.setBrush(i < net_strength ? tesla_theme::text() : tesla_theme::panel_pressed());
    p.drawEllipse(QPoint(MARGIN + 9 + i * 32, 229), 9, 9);
  }
  if (recording_audio) {
    p.setBrush(mic_indicator_pressed ? tesla_theme::danger() : danger_fill);
    p.drawRoundedRect(mic_indicator_btn, mic_indicator_btn.height() / 2, mic_indicator_btn.height() / 2);
    p.drawPixmap(mic_indicator_btn.center().x() - mic_img.width() / 2, mic_indicator_btn.center().y() - mic_img.height() / 2, mic_img);
  }

  const QRect r(MARGIN, 256, width() - 2 * MARGIN, 56);
  if (net_type == "Hotspot") {
    p.drawPixmap(r.x(), r.y() + (r.height() - link_img.height()) / 2, link_img);
  } else {
    const QString text = net_type == network_type[cereal::DeviceState::NetworkType::WIFI] ? wifi_addr : net_type;
    QFont font = InterFont(36);
    // the longest addresses are wider than the sidebar
    while (font.pixelSize() > 28 && QFontMetrics(font).horizontalAdvance(text) > r.width()) {
      font.setPixelSize(font.pixelSize() - 1);
    }
    p.setFont(font);
    p.setPen(tesla_theme::text());
    p.drawText(r, Qt::AlignLeft | Qt::AlignVCenter, text);
  }

  // metrics
  drawMetric(p, temp_status, 376);
  drawMetric(p, panda_status, 536);
  drawMetric(p, connect_status, 696);

  if (!onroad) {
    p.drawPixmap(MARGIN, height() - MARGIN - logo_img.height(), logo_img);
  }
}

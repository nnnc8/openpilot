#include "selfdrive/ui/qt/widgets/myqrcodes.h"

#include <QDebug>
#include <QJsonDocument>
#include <QJsonObject>
#include <QLabel>
#include <QPushButton>
#include <QStackedWidget>
#include <QTimer>
#include <QVBoxLayout>

#include <QrCode.hpp>

#include "common/params.h"
#include "selfdrive/ui/qt/request_repeater.h"
#include "selfdrive/ui/qt/tesla_theme.h"
#include "selfdrive/ui/qt/util.h"
#include "selfdrive/ui/qt/qt_window.h"

using qrcodegen::QrCode;

MyFootageQRWidget::MyFootageQRWidget(QWidget* parent) : QWidget(parent) {
  timer = new QTimer(this);
  connect(timer, &QTimer::timeout, this, &MyFootageQRWidget::refresh);
}

void MyFootageQRWidget::showEvent(QShowEvent *event) {
  refresh();
  timer->start(5 * 60 * 1000);
  device()->setOffroadBrightness(100);
}

void MyFootageQRWidget::hideEvent(QHideEvent *event) {
  timer->stop();
  device()->setOffroadBrightness(BACKLIGHT_OFFROAD);
}

void MyFootageQRWidget::refresh() {
  if (wifi == nullptr) {
    wifi = new WifiManager(this);
  }
  QString myIp = wifi->getIp4Address();
  // made by the web server when it starts for the first time
  QString password = QString::fromStdString(Params().get("FleetManagerPassword"));
  QString qrString = "http://" + myIp + ":8082/login";
  if (!password.isEmpty()) {
    qrString += "?key=" + password;
  }
  this->updateQrCode(qrString);
  update();
}

void MyFootageQRWidget::updateQrCode(const QString &text) {
  QrCode qr = QrCode::encodeText(text.toUtf8().data(), QrCode::Ecc::LOW);
  qint32 sz = qr.getSize();
  QImage im(sz, sz, QImage::Format_RGB32);

  QRgb black = qRgb(0, 0, 0);
  QRgb white = qRgb(255, 255, 255);
  for (int y = 0; y < sz; y++) {
    for (int x = 0; x < sz; x++) {
      im.setPixel(x, y, qr.getModule(x, y) ? black : white);
    }
  }

  // Integer division to prevent anti-aliasing, with a 4 module white margin so phones can find the code
  int final_sz = (width() / (sz + 8)) * sz;
  img = QPixmap::fromImage(im.scaled(final_sz, final_sz, Qt::KeepAspectRatio), Qt::MonoOnly);
}

void MyFootageQRWidget::paintEvent(QPaintEvent *e) {
  QPainter p(this);
  p.fillRect(rect(), Qt::white);

  QSize s = (size() - img.size()) / 2;
  p.drawPixmap(s.width(), s.height(), img);
}


MyFootagePopup::MyFootagePopup(QWidget *parent) : DialogBase(parent) {
  QHBoxLayout *hlayout = new QHBoxLayout(this);
  hlayout->setContentsMargins(0, 0, 0, 0);
  hlayout->setSpacing(0);

  setStyleSheet(tesla_theme::css(R"(
    MyFootagePopup { background-color: @background; }
    QLabel { color: @text; font-size: 44px; }
    #title { font-size: 56px; font-weight: bold; }
    #password { font-size: 88px; font-weight: bold; }
    #caption { color: @muted; font-size: 36px; }
    QPushButton { border: none; border-radius: 56px; background-color: @button; }
    QPushButton:pressed { background-color: @button_pressed; }
  )"));

  auto add_label = [this](QVBoxLayout *layout, const QString &text, const QString &name = "") {
    QLabel *label = new QLabel(text, this);
    label->setObjectName(name);
    label->setWordWrap(true);
    layout->addWidget(label);
  };

  QVBoxLayout *vlayout = new QVBoxLayout();
  vlayout->setContentsMargins(80, 64, 80, 64);
  vlayout->setSpacing(0);
  hlayout->addLayout(vlayout, 1);

  QPushButton *close = new QPushButton(this);
  close->setIcon(QIcon("../assets/icons/friday_close.svg"));
  close->setIconSize(QSize(48, 48));
  close->setFixedSize(112, 112);
  vlayout->addWidget(close, 0, Qt::AlignLeft);
  QObject::connect(close, &QPushButton::clicked, this, &QDialog::reject);

  const QString password = QString::fromStdString(Params().get("FleetManagerPassword"));
  vlayout->addStretch();
  add_label(vlayout, tr("Watch and/or download recordings from comma device cameras"), "title");
  vlayout->addSpacing(48);
  add_label(vlayout, tr("Connect your smartphone and comma device to the same Wi-Fi network"));
  vlayout->addSpacing(24);
  add_label(vlayout, tr("Scan the QR code on the right to log in"));
  vlayout->addSpacing(72);
  add_label(vlayout, tr("Password"), "caption");
  add_label(vlayout, password.isEmpty() ? "-" : password, "password");
  vlayout->addStretch();

  // QR code
  MyFootageQRWidget *qr = new MyFootageQRWidget(this);
  hlayout->addWidget(qr, 1);
}

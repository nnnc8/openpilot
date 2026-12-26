#include "selfdrive/ui/qt/widgets/myqrcodes.h"

#include <QDebug>
#include <QJsonDocument>
#include <QJsonObject>
#include <QLabel>
#include <QPushButton>
#include <QRandomGenerator>
#include <QStackedWidget>
#include <QTimer>
#include <QVBoxLayout>

#include <QrCode.hpp>

#include "common/params.h"
#include "selfdrive/ui/qt/offroad/friday_panel.h"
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


PhonePagePopup::PhonePagePopup(QWidget *parent) : DialogBase(parent) {
  QHBoxLayout *hlayout = new QHBoxLayout(this);
  hlayout->setContentsMargins(0, 0, 0, 0);
  hlayout->setSpacing(0);

  setStyleSheet(tesla_theme::css(R"(
    PhonePagePopup { background-color: @background; }
    QLabel { color: @text; font-size: 48px; }
    #title { font-size: 60px; }
    #password { font-size: 84px; }
    #caption, #effect { color: @muted; font-size: 36px; }
    #note { color: @caution; font-size: 36px; }
    #close { border: none; border-radius: 56px; background-color: @button; }
    #new_password { border: none; border-radius: 16px; padding: 0 32px; color: @text; font-size: 36px; background-color: @button; }
    #close:pressed, #new_password:pressed { background-color: @button_pressed; }
  )"));

  auto create_label = [](const QString &text, const QString &name) {
    QLabel *label = new QLabel(text);
    label->setObjectName(name);
    label->setWordWrap(true);
    return label;
  };

  QVBoxLayout *vlayout = new QVBoxLayout();
  vlayout->setContentsMargins(80, 64, 80, 48);
  vlayout->setSpacing(0);
  hlayout->addLayout(vlayout, 1);

  QPushButton *close = new QPushButton(this);
  close->setObjectName("close");
  close->setIcon(QIcon("../assets/icons/friday_close.svg"));
  close->setIconSize(QSize(48, 48));
  close->setFixedSize(112, 112);
  QObject::connect(close, &QPushButton::clicked, this, &QDialog::reject);
  QHBoxLayout *header = new QHBoxLayout();
  header->setSpacing(32);
  header->addWidget(close);
  header->addWidget(create_label(tr("Phone Console"), "title"), 1);
  vlayout->addLayout(header);

  vlayout->addStretch();
  vlayout->addWidget(create_label(tr("Connect this device to the hotspot of your phone, or both to the same Wi-Fi. Then scan the QR code to log in."), "caption"));
  vlayout->addSpacing(32);

  // the web server makes the password when it starts for the first time
  const QString password = QString::fromStdString(Params().get("FleetManagerPassword"));
  QHBoxLayout *password_layout = new QHBoxLayout();
  password_layout->setSpacing(32);
  password_layout->addWidget(create_label(tr("Password"), "caption"));
  QLabel *password_label = create_label(password.isEmpty() ? "-" : password, "password");
  password_layout->addWidget(password_label, 1);
  QPushButton *new_password = new QPushButton(tr("Change"));
  new_password->setObjectName("new_password");
  new_password->setFixedHeight(96);
  password_layout->addWidget(new_password);
  vlayout->addLayout(password_layout);
  vlayout->addSpacing(32);

  FridayToggle *enabled = new FridayToggle("fleetmanager", tr("Recordings Web Page"),
    tr("Reboot the device if your phone still can't open it after you turn this on."), "../assets/icons/friday_dashcam.svg", "", this);
  FridayToggle *door_locks = new FridayToggle("RemoteDoorLocks", tr("Lock Doors by Phone"),
    tr("Works while the car is on and in park. Try it with a window open first, and check that you can get back in."),
    "../assets/icons/friday_file_server.svg", tr("From the next start"), this);
  door_locks->setNote([] {
    Params params;
    if (params.getBool("toyota_stock_long")) return tr("No effect while the factory cruise control is used");
    return params.getBool("fleetmanager") ? QString() : tr("Needs the recordings web page");
  });
  door_locks->showDescription();
  QObject::connect(enabled, &ParamControl::toggleFlipped, door_locks, &FridayToggle::updateNote);
  vlayout->addWidget(horizontal_line());
  vlayout->addWidget(enabled);
  vlayout->addWidget(horizontal_line());
  vlayout->addWidget(door_locks);
  vlayout->addStretch();

  // QR code
  MyFootageQRWidget *qr = new MyFootageQRWidget(this);
  hlayout->addWidget(qr, 1);

  QObject::connect(new_password, &QPushButton::clicked, [=]() {
    const QString question = tr("Make a new password? It logs out every phone. You need the new one to log in again.");
    if (!ConfirmationDialog::confirm(question, tr("Change"), this)) return;

    QString digits;
    for (int i = 0; i < 8; i++) {
      digits += QString::number(QRandomGenerator::system()->bounded(10));
    }
    Params().put("FleetManagerPassword", digits.toStdString());
    password_label->setText(digits);
    qr->refresh();
  });
}

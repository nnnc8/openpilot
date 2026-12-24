#pragma once

#include <QLabel>
#include <QStackedWidget>
#include <QVBoxLayout>
#include <QWidget>

#include "selfdrive/ui/qt/widgets/input.h"
#include "selfdrive/ui/qt/network/wifi_manager.h" // to get IP from comma device dynamically

// footage QR code
class MyFootageQRWidget : public QWidget {
  Q_OBJECT

public:
  explicit MyFootageQRWidget(QWidget* parent = 0);
  void paintEvent(QPaintEvent*) override;
  void refresh();

private:
  QPixmap img;
  QTimer *timer;
  void updateQrCode(const QString &text);
  void showEvent(QShowEvent *event) override;
  void hideEvent(QHideEvent *event) override;
  WifiManager *wifi = nullptr;
};


// Everything about the web page for the phone: its QR code, password and settings
class PhonePagePopup : public DialogBase {
  Q_OBJECT

public:
  explicit PhonePagePopup(QWidget* parent);
};


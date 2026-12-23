#include "selfdrive/ui/qt/widgets/toggle.h"

#include <algorithm>

#include <QPainter>

#include "selfdrive/ui/qt/tesla_theme.h"

Toggle::Toggle(QWidget *parent) : QAbstractButton(parent),
_height(80),
_height_rect(72),
on(false),
_anim(new QPropertyAnimation(this, "offset_circle", this))
{
  _radius = _height / 2;
  _x_circle = _radius;
  _y_circle = _radius;
  _y_rect = (_height - _height_rect)/2;
  circleColor = QColor(0xffffff); // placeholder
  green = QColor(0xffffff); // placeholder
  setEnabled(true);
}

void Toggle::paintEvent(QPaintEvent *e) {
  this->setFixedHeight(_height);
  QPainter p(this);
  p.setPen(Qt::NoPen);
  p.setRenderHint(QPainter::Antialiasing, true);

  // the track and the knob change color as the knob passes
  const double progress = double(_x_circle - _radius) / (width() - 2 * _radius);
  QColor on_color = green;
  on_color.setAlphaF(std::clamp(progress, 0.0, 1.0));
  const QRectF track(0, _y_rect, width(), _height_rect);
  p.setBrush(enabled ? tesla_theme::panel_pressed() : tesla_theme::panel_hover());
  p.drawRoundedRect(track, _height_rect / 2, _height_rect / 2);
  p.setBrush(on_color);
  p.drawRoundedRect(track, _height_rect / 2, _height_rect / 2);

  const int knob = _height_rect / 2 - 8;
  p.setBrush(circleColor);
  p.drawEllipse(QPointF(_x_circle, _y_circle), knob, knob);
  QColor knob_on_color = tesla_theme::on_accent();
  knob_on_color.setAlphaF(on_color.alphaF());
  p.setBrush(knob_on_color);
  p.drawEllipse(QPointF(_x_circle, _y_circle), knob, knob);
}

void Toggle::mouseReleaseEvent(QMouseEvent *e) {
  if (!enabled) {
    return;
  }
  const int left = _radius;
  const int right = width() - _radius;
  if ((_x_circle != left && _x_circle != right) || !this->rect().contains(e->localPos().toPoint())) {
    // If mouse release isn't in rect or animation is running, don't parse touch events
    return;
  }
  if (e->button() & Qt::LeftButton) {
    togglePosition();
    emit stateChanged(on);
  }
}

void Toggle::togglePosition() {
  on = !on;
  const int left = _radius;
  const int right = width() - _radius;
  _anim->setStartValue(on ? left + immediateOffset : right - immediateOffset);
  _anim->setEndValue(on ? right : left);
  _anim->setDuration(animation_duration);
  _anim->start();
  repaint();
}

void Toggle::enterEvent(QEvent *e) {
  QAbstractButton::enterEvent(e);
}

bool Toggle::getEnabled() {
  return enabled;
}

void Toggle::setEnabled(bool value) {
  enabled = value;
  if (value) {
    circleColor = tesla_theme::text();
    green = tesla_theme::accent();
  } else {
    circleColor = tesla_theme::text_disabled();
    green = tesla_theme::text_disabled();
  }
}

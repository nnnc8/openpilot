#include "selfdrive/ui/qt/offroad/journey_board.h"

#include <algorithm>
#include <array>
#include <cmath>

#include <QDateTime>
#include <QHBoxLayout>
#include <QPainter>
#include <QPainterPath>
#include <QPushButton>
#include <QVBoxLayout>

#include "common/timing.h"
#include "selfdrive/ui/qt/journey_recorder.h"
#include "selfdrive/ui/qt/tesla_theme.h"
#include "selfdrive/ui/qt/widgets/input.h"

namespace {

const int RECENT_TRIPS = 8;
const int UTC_OFFSET = 8 * 3600;  // the device's own clock setting is UTC

// blue is the system assisting, white is the driver
const QColor FULL_COLOR = tesla_theme::blue();
const QColor STEER_COLOR = tesla_theme::blue_dark();
const QColor MANUAL_COLOR = tesla_theme::text();

const QString PRIMARY = tesla_theme::text().name();
const QString SECONDARY = tesla_theme::text_muted().name();

const int SMALL = 36, MEDIUM = 48, LARGE = 108;

QDateTime local_time(double t) {
  return QDateTime::fromSecsSinceEpoch(t, Qt::OffsetFromUTC, UTC_OFFSET);
}

QString weekday(const QDate &date) {
  return QString("一二三四五六日").mid(date.dayOfWeek() - 1, 1);
}

QString format_day(const QDate &date, bool with_weekday = true) {
  const QDate today = local_time(seconds_since_epoch()).date();
  if (date == today) return "今天";
  if (date == today.addDays(-1)) return "昨天";
  const QString day = QString("%1/%2").arg(date.month()).arg(date.day());
  return with_weekday ? day + " 週" + weekday(date) : day;
}

QString format_distance(double meters) {
  const double km = meters / 1000.;
  return km < 99.95 ? QString::number(km, 'f', 1) : QLocale(QLocale::English).toString(qlonglong(std::lround(km)));
}

QString format_duration(double seconds) {
  const int minutes = std::lround(seconds / 60.);
  if (minutes < 60) return QString("%1 分").arg(minutes);
  return QString("%1 小時 %2 分").arg(minutes / 60).arg(minutes % 60);
}

QString format_speed(double speed) {
  return QString::number(std::lround(3.6 * speed));
}

QString format_share(double part, double whole) {
  return QString("%1%").arg(whole > 0. ? std::lround(100. * part / whole) : 0);
}

QString format_engine_off(const JourneyTrip &trip) {
  const auto share = trip.engine_off_share();
  return share ? QString("純電 %1").arg(format_share(*share, 1.)) : "";
}

// percentages that add up to 100, by rounding up the ones that lose the most from rounding down
std::array<int, 3> split_shares(const JourneyTrip &trip) {
  const double total = trip.distance();
  if (total <= 0. || !std::isfinite(total)) return {};

  const std::array<double, 3> exact = {100. * (trip.full_distance / total), 100. * (trip.steer_distance / total), 100. * (trip.manual_distance / total)};
  std::array<int, 3> shares = {(int)exact[0], (int)exact[1], (int)exact[2]};
  std::array<size_t, 3> order = {0, 1, 2};
  std::sort(order.begin(), order.end(), [&](size_t a, size_t b) { return exact[a] - shares[a] > exact[b] - shares[b]; });
  const int missing = 100 - shares[0] - shares[1] - shares[2];
  for (int i = 0; i < std::min(missing, 3); ++i) shares[order[i]]++;
  return shares;
}

QString format_events(const JourneyTrip &trip) {
  QStringList events;
  if (trip.takeovers > 0) events << QString("接管 %1").arg(trip.takeovers);
  if (trip.hard_brakes > 0) events << QString("重煞車 %1").arg(trip.hard_brakes);
  return events.join("  ");
}

// a large number with a small unit
QString with_unit(const QString &number, const QString &unit, int unit_size = MEDIUM) {
  return QString("%1<span style='font-size: %2px; color: %3;'> %4</span>").arg(number).arg(unit_size).arg(SECONDARY, unit);
}

void add_distance(JourneyTrip &sum, const JourneyTrip &trip) {
  sum.full_distance += trip.full_distance;
  sum.steer_distance += trip.steer_distance;
  sum.manual_distance += trip.manual_distance;
}

QLabel *make_label(int size, const QString &color, const QString &text = "") {
  QLabel *label = new QLabel(text);
  label->setStyleSheet(QString("font-size: %1px; color: %2;").arg(size).arg(color));
  return label;
}

QFrame *make_line() {
  QFrame *line = new QFrame();
  line->setFixedHeight(1);
  line->setStyleSheet("background-color: rgba(255, 255, 255, 28);");
  return line;
}

QHBoxLayout *make_header(QLabel *title, QLabel *detail) {
  QHBoxLayout *header = new QHBoxLayout();
  header->addWidget(title, 0, Qt::AlignBaseline);
  header->addStretch(1);
  header->addWidget(detail, 0, Qt::AlignBaseline);
  return header;
}

// name and share of one part of the bar
QLabel *add_legend(QHBoxLayout *layout, const QColor &color, const QString &name) {
  QLabel *swatch = new QLabel();
  swatch->setFixedSize(22, 22);
  swatch->setStyleSheet(QString("background-color: %1; border-radius: 4px;").arg(color.name()));
  QLabel *share = make_label(SMALL, PRIMARY);
  layout->addWidget(swatch);
  layout->addSpacing(14);
  layout->addWidget(make_label(SMALL, SECONDARY, name));
  layout->addSpacing(12);
  layout->addWidget(share);
  layout->addSpacing(56);
  return share;
}

std::vector<std::pair<double, QColor>> split(const JourneyTrip &trip) {
  return {{trip.full_distance, FULL_COLOR}, {trip.steer_distance, STEER_COLOR}, {trip.manual_distance, MANUAL_COLOR}};
}

}  // namespace

// JourneySplitBar

JourneySplitBar::JourneySplitBar(int height, QWidget *parent) : QWidget(parent) {
  setFixedHeight(height);
}

void JourneySplitBar::setTrip(const JourneyTrip &t) {
  trip = t;
  update();
}

void JourneySplitBar::paintEvent(QPaintEvent *event) {
  const double total = trip.distance();
  if (total <= 0.) return;

  QPainter p(this);
  p.setRenderHint(QPainter::Antialiasing);
  QPainterPath shape;
  shape.addRoundedRect(rect(), height() / 2., height() / 2.);
  p.setClipPath(shape);

  const int gap = 3;
  double x = 0.;
  for (const auto &[distance, color] : split(trip)) {
    const double w = width() * distance / total;
    if (w >= 1.) p.fillRect(QRectF(x, 0, x + w < width() - 1 ? std::max(1., w - gap) : w, height()), color);
    x += w;
  }
}

// JourneyTripView

JourneyTripView::JourneyTripView(int figure_size, QWidget *parent) : QWidget(parent), unit_size(figure_size > LARGE ? 72 : MEDIUM) {
  QVBoxLayout *layout = new QVBoxLayout(this);
  layout->setContentsMargins(0, 0, 0, 0);
  layout->setSpacing(0);

  title = make_label(MEDIUM, PRIMARY);
  time = make_label(SMALL, SECONDARY);
  layout->addLayout(make_header(title, time));
  layout->addSpacing(28);

  QHBoxLayout *figures = new QHBoxLayout();
  figures->setSpacing(60);
  distance = make_label(figure_size, PRIMARY);
  duration = make_label(figure_size, PRIMARY);
  figures->addWidget(distance);
  figures->addWidget(duration);
  speed = make_label(figure_size, PRIMARY);
  figures->addWidget(speed);
  figures->addStretch(1);
  layout->addLayout(figures);
  layout->addSpacing(32);

  bar = new JourneySplitBar(28);
  layout->addWidget(bar);
  layout->addSpacing(26);

  QHBoxLayout *legend = new QHBoxLayout();
  legend->setSpacing(0);
  full_share = add_legend(legend, FULL_COLOR, "全輔助");
  steer_share = add_legend(legend, STEER_COLOR, "只輔助轉向");
  manual_share = add_legend(legend, MANUAL_COLOR, "自己開");
  legend->addStretch(1);
  engine_off = make_label(SMALL, PRIMARY);
  legend->addWidget(engine_off);
  layout->addLayout(legend);
}

void JourneyTripView::setTrip(const JourneyTrip &trip, bool in_progress) {
  title->setText(in_progress ? "這一趟" : "上一趟");
  if (trip.start_time > 0.) {
    const QDateTime start = local_time(trip.start_time);
    time->setText(QString("%1  %2 – %3").arg(format_day(start.date()), start.toString("HH:mm"),
                                             in_progress ? "現在" : local_time(trip.end_time()).toString("HH:mm")));
  } else {
    time->setText("時間不明");
  }

  distance->setText(with_unit(format_distance(trip.distance()), "公里", unit_size));
  const int minutes = std::lround(trip.duration / 60.);
  duration->setText((minutes >= 60 ? with_unit(QString::number(minutes / 60), "小時 ", unit_size) : "") +
                    with_unit(QString::number(minutes % 60), "分", unit_size));

  speed->setText(QString("<span style='font-size: %1px; color: %2;'>平均 </span>").arg(MEDIUM).arg(SECONDARY)
                 + with_unit(format_speed(trip.average_speed()), "km/h", unit_size));
  speed->setVisible(trip.average_speed() > 0.);

  bar->setTrip(trip);
  const auto shares = split_shares(trip);
  full_share->setText(QString("%1%").arg(shares[0]));
  steer_share->setText(QString("%1%").arg(shares[1]));
  manual_share->setText(QString("%1%").arg(shares[2]));
  engine_off->setText(format_engine_off(trip));
}

// JourneyWeekChart

JourneyWeekChart::JourneyWeekChart(QWidget *parent) : QWidget(parent) {
  setFixedHeight(330);
}

void JourneyWeekChart::setDays(const std::vector<Day> &d) {
  days = d;
  update();
}

void JourneyWeekChart::paintEvent(QPaintEvent *event) {
  if (days.empty()) return;

  QPainter p(this);
  p.setRenderHint(QPainter::Antialiasing);
  QFont f = font();
  f.setPixelSize(SMALL);
  p.setFont(f);

  double longest = 0.;
  for (const auto &day : days) longest = std::max(longest, day.sum.distance());

  const int text_height = 52, bar_width = 48, gap = 3;
  const int baseline = height() - text_height;
  const int max_height = baseline - text_height;
  const double slot = width() / (double)days.size();

  p.fillRect(0, baseline, width(), 1, QColor(255, 255, 255, 28));

  for (size_t i = 0; i < days.size(); ++i) {
    const JourneyTrip &sum = days[i].sum;
    const bool is_today = i == days.size() - 1;
    const double center = slot * (i + 0.5);

    p.setPen(is_today ? QColor(PRIMARY) : QColor(SECONDARY));
    p.drawText(QRectF(slot * i, baseline, slot, text_height), Qt::AlignHCenter | Qt::AlignBottom, days[i].label);
    if (sum.distance() <= 0.) continue;

    const double bar_height = std::max(4., max_height * sum.distance() / longest);
    const QRectF bar(center - bar_width / 2., baseline - bar_height, bar_width, bar_height);
    p.drawText(QRectF(slot * i, bar.top() - text_height, slot, text_height - 8), Qt::AlignHCenter | Qt::AlignBottom,
               format_distance(sum.distance()));

    // round at the top, square at the baseline
    p.save();
    QPainterPath shape;
    shape.addRoundedRect(bar.adjusted(0, 0, 0, 8), 6, 6);
    p.setClipPath(shape);
    p.setClipRect(bar, Qt::IntersectClip);
    double bottom = baseline;
    for (const auto &[distance, color] : split(sum)) {
      const double h = bar_height * distance / sum.distance();
      const bool top = bottom - h <= bar.top() + 1;
      if (h >= 1.) p.fillRect(QRectF(bar.left(), top ? bottom - h : bottom - h + gap, bar_width, top ? h : std::max(1., h - gap)), color);
      bottom -= h;
    }
    p.restore();
  }
}

// JourneyBoardPanel

JourneyBoardPanel::JourneyBoardPanel(QWidget *parent) : QWidget(parent) {
  QVBoxLayout *main_layout = new QVBoxLayout(this);
  main_layout->setSpacing(0);

  empty = make_label(MEDIUM, SECONDARY, "還沒有旅程\n\n開車超過 100 公尺，就會自動記錄。");
  empty->setAlignment(Qt::AlignCenter);
  main_layout->addWidget(empty, 1);

  content = new QWidget();
  main_layout->addWidget(content);
  QVBoxLayout *layout = new QVBoxLayout(content);
  layout->setContentsMargins(20, 20, 20, 0);
  layout->setSpacing(0);

  const int section_spacing = 48;
  auto add_section = [=]() {
    layout->addSpacing(section_spacing);
    layout->addWidget(make_line());
    layout->addSpacing(section_spacing);
  };

  last_trip = new JourneyTripView(LARGE);
  layout->addWidget(last_trip);
  layout->addSpacing(26);

  trip_details = make_label(SMALL, SECONDARY);
  layout->addWidget(trip_details);
  add_section();

  // last 7 days
  week_summary = make_label(SMALL, SECONDARY);
  layout->addLayout(make_header(make_label(MEDIUM, PRIMARY, "近 7 天"), week_summary));
  layout->addSpacing(20);
  week_chart = new JourneyWeekChart();
  layout->addWidget(week_chart);

  // the trips before the last one
  recent = new QWidget();
  QVBoxLayout *recent_layout = new QVBoxLayout(recent);
  recent_layout->setContentsMargins(0, section_spacing, 0, 0);
  recent_layout->setSpacing(0);
  recent_layout->addWidget(make_line());
  recent_layout->addSpacing(section_spacing);
  recent_layout->addWidget(make_label(MEDIUM, PRIMARY, "更早的旅程"));
  recent_layout->addSpacing(16);
  for (int i = 0; i < RECENT_TRIPS; ++i) {
    Row row;
    row.widget = new QWidget();
    row.widget->setFixedHeight(88);
    QHBoxLayout *row_layout = new QHBoxLayout(row.widget);
    row_layout->setContentsMargins(0, 0, 0, 0);
    row_layout->setSpacing(24);
    row.time = make_label(SMALL, SECONDARY);
    row.time->setFixedWidth(220);
    row.distance = make_label(SMALL, PRIMARY);
    row.distance->setFixedWidth(180);
    row.duration = make_label(SMALL, SECONDARY);
    row.duration->setFixedWidth(225);
    row.speed = make_label(SMALL, SECONDARY);
    row.speed->setFixedWidth(150);
    row.engine_off = make_label(SMALL, SECONDARY);
    row.engine_off->setFixedWidth(170);
    row.bar = new JourneySplitBar(12);
    row.events = make_label(SMALL, SECONDARY);
    row.events->setFixedWidth(290);
    row.events->setAlignment(Qt::AlignRight | Qt::AlignVCenter);
    row_layout->addWidget(row.time);
    row_layout->addWidget(row.distance);
    row_layout->addWidget(row.duration);
    row_layout->addWidget(row.speed);
    row_layout->addWidget(row.engine_off);
    row_layout->addWidget(row.bar, 1);
    row_layout->addWidget(row.events);
    recent_layout->addWidget(row.widget);
    rows.push_back(row);
  }
  layout->addWidget(recent);
  add_section();

  // totals
  totals_section = new QWidget();
  main_layout->addWidget(totals_section);
  layout = new QVBoxLayout(totals_section);
  layout->setContentsMargins(20, 0, 20, 20);
  layout->setSpacing(0);
  total_note = make_label(SMALL, SECONDARY, "含改版前的累計");
  layout->addLayout(make_header(make_label(MEDIUM, PRIMARY, "累計"), total_note));
  layout->addSpacing(24);
  QGridLayout *totals = new QGridLayout();
  totals->setVerticalSpacing(10);
  auto add_total = [=](const QString &name) {
    const int column = totals->columnCount();
    QLabel *value = make_label(72, PRIMARY);
    totals->addWidget(make_label(SMALL, SECONDARY, name), 0, column);
    totals->addWidget(value, 1, column);
    totals->setColumnStretch(column, 1);
    return value;
  };
  total_distance = add_total("里程");
  total_time = add_total("行進時間");
  total_full = add_total("全輔助里程");
  layout->addLayout(totals);
  layout->addSpacing(section_spacing);

  QPushButton *reset_btn = new QPushButton("清除旅程資料");
  reset_btn->setStyleSheet(QString(R"(
    QPushButton { font-size: %1px; color: %2; padding: 24px 40px; border: none; border-radius: 16px; background-color: %3; }
    QPushButton:pressed { background-color: %4; }
  )").arg(SMALL).arg(PRIMARY, tesla_theme::panel_hover().name(), tesla_theme::panel_pressed().name()));
  QObject::connect(reset_btn, &QPushButton::clicked, this, &JourneyBoardPanel::reset);
  layout->addWidget(reset_btn, 0, Qt::AlignLeft);
  main_layout->addStretch(0);

  timer = new QTimer(this);
  timer->setInterval(5000);
  QObject::connect(timer, &QTimer::timeout, this, &JourneyBoardPanel::refresh);

  journeyRecorder();  // start recording
}

void JourneyBoardPanel::showEvent(QShowEvent *event) {
  refresh();
  timer->start();
}

void JourneyBoardPanel::hideEvent(QHideEvent *event) {
  timer->stop();
}

void JourneyBoardPanel::refresh() {
  std::vector<JourneyTrip> trips = journeyRecorder()->trips();
  const auto current = journeyRecorder()->currentTrip();
  if (current) trips.push_back(*current);

  const bool has_totals = refreshTotals(trips);
  totals_section->setVisible(has_totals);
  empty->setVisible(trips.empty());
  content->setVisible(!trips.empty());
  if (trips.empty()) return;

  last_trip->setTrip(trips.back(), current.has_value());
  refreshDetails(trips.back());
  refreshWeek(trips);
  refreshRecent(trips);
}

void JourneyBoardPanel::refreshDetails(const JourneyTrip &trip) {
  QStringList details;
  if (trip.moving_speed() > 0.) details << QString("不含停等 %1 km/h").arg(format_speed(trip.moving_speed()));
  details << QString("停等 %1").arg(format_duration(std::max(0., trip.duration - trip.moving_time)));
  details << QString("接管 %1 次").arg(trip.takeovers);
  details << QString("重煞車 %1 次").arg(trip.hard_brakes);
  trip_details->setText(details.join("　·　"));
}

void JourneyBoardPanel::refreshWeek(const std::vector<JourneyTrip> &trips) {
  // the clock can be behind after a restart without network
  const QDate today = local_time(std::max(seconds_since_epoch(), trips.back().end_time())).date();

  std::vector<JourneyWeekChart::Day> days;
  for (int i = 6; i >= 0; --i) {
    days.push_back({i == 0 ? "今天" : "週" + weekday(today.addDays(-i)), {}});
  }

  int count = 0;
  JourneyTrip sum;
  for (const auto &trip : trips) {
    if (trip.start_time <= 0.) continue;
    const int days_ago = local_time(trip.start_time).date().daysTo(today);
    if (days_ago < 0 || days_ago > 6) continue;
    add_distance(days[6 - days_ago].sum, trip);
    add_distance(sum, trip);
    count++;
  }

  week_summary->setText(count == 0 ? "沒有旅程" : QString("%1 趟　·　%2 公里　·　全輔助 %3")
                        .arg(count).arg(format_distance(sum.distance()), format_share(sum.full_distance, sum.distance())));
  week_chart->setDays(days);
}

void JourneyBoardPanel::refreshRecent(const std::vector<JourneyTrip> &trips) {
  recent->setVisible(trips.size() > 1);
  for (size_t i = 0; i < rows.size(); ++i) {
    const Row &row = rows[i];
    row.widget->setVisible(i + 1 < trips.size());
    if (i + 1 >= trips.size()) continue;

    const JourneyTrip &trip = trips[trips.size() - 2 - i];
    const QDateTime start = local_time(trip.start_time);
    row.time->setText(trip.start_time > 0. ? format_day(start.date(), false) + start.toString("  HH:mm") : "時間不明");
    row.distance->setText(format_distance(trip.distance()) + " 公里");
    row.duration->setText(format_duration(trip.duration));
    row.speed->setText(trip.average_speed() > 0. ? format_speed(trip.average_speed()) + " km/h" : "");
    row.engine_off->setText(format_engine_off(trip));
    row.bar->setTrip(trip);
    row.events->setText(format_events(trip));
  }
}

bool JourneyBoardPanel::refreshTotals(const std::vector<JourneyTrip> &trips) {
  // read every time instead of imported once, as the older version keeps counting when it's installed again
  JourneySummary total = parse_old_journey_totals(params.get("FridayJourneyBoard"));
  total_note->setVisible(total.distance > 0.);
  for (const auto &trip : trips) {
    total.distance += trip.distance();
    total.moving_time += trip.moving_time;
    total.full_distance += trip.full_distance;
  }
  total_distance->setText(with_unit(format_distance(total.distance), "公里"));
  total_time->setText(with_unit(format_distance(total.moving_time / 3.6), "小時"));
  total_full->setText(with_unit(format_distance(total.full_distance), QString("公里（%1）").arg(format_share(total.full_distance, total.distance))));
  return total.distance > 0.;
}

void JourneyBoardPanel::reset() {
  if (ConfirmationDialog::confirm("要清除所有旅程和累計嗎？清除後無法復原。", "清除", this)) {
    params.remove("FridayJourneyBoard");
    journeyRecorder()->clear();
    refresh();
  }
}

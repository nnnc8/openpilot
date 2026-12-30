#pragma once

#include <vector>

#include <QGridLayout>
#include <QLabel>
#include <QTimer>
#include <QWidget>

#include "common/journey.h"
#include "common/params.h"

// One horizontal bar, split by who was driving
class JourneySplitBar : public QWidget {
  Q_OBJECT

public:
  explicit JourneySplitBar(int height, QWidget *parent = nullptr);
  void setTrip(const JourneyTrip &t);

private:
  void paintEvent(QPaintEvent *event) override;
  JourneyTrip trip;
};

// When, how far, how long and who was driving
class JourneyTripView : public QWidget {
  Q_OBJECT

public:
  explicit JourneyTripView(int figure_size, QWidget *parent = nullptr);
  void setTrip(const JourneyTrip &trip, bool in_progress);

private:
  const int unit_size;
  QLabel *title, *time, *distance, *duration, *speed;
  JourneySplitBar *bar;
  QLabel *full_share, *steer_share, *manual_share, *engine_off;
};

// The distance of each of the last 7 days
class JourneyWeekChart : public QWidget {
  Q_OBJECT

public:
  struct Day {
    QString label;
    JourneyTrip sum;
  };

  explicit JourneyWeekChart(QWidget *parent = nullptr);
  void setDays(const std::vector<Day> &d);

private:
  void paintEvent(QPaintEvent *event) override;
  std::vector<Day> days;
};

class JourneyBoardPanel : public QWidget {
  Q_OBJECT

public:
  explicit JourneyBoardPanel(QWidget *parent = nullptr);

private:
  void showEvent(QShowEvent *event) override;
  void hideEvent(QHideEvent *event) override;
  void refresh();
  void refreshDetails(const JourneyTrip &trip);
  void refreshWeek(const std::vector<JourneyTrip> &trips);
  void refreshRecent(const std::vector<JourneyTrip> &trips);
  bool refreshTotals(const std::vector<JourneyTrip> &trips);
  void reset();

  struct Row {
    QWidget *widget;
    QLabel *time, *distance, *duration, *speed, *engine_off, *events;
    JourneySplitBar *bar;
  };

  Params params;
  QTimer *timer;

  QLabel *empty;
  QWidget *content, *totals_section;

  JourneyTripView *last_trip;
  QLabel *trip_details;

  QLabel *week_summary;
  JourneyWeekChart *week_chart;

  QWidget *recent;
  std::vector<Row> rows;

  QLabel *total_distance, *total_time, *total_full, *total_note;
};

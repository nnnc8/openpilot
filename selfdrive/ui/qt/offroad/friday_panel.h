#pragma once

#include <functional>
#include <vector>

#include <QLabel>
#include <QStackedLayout>
#include <QStackedWidget>

#include "selfdrive/ui/qt/offroad/timpilot.h"
#include "selfdrive/ui/qt/widgets/controls.h"

// A toggle that always shows when a change takes effect, and a note when it currently does nothing.
class FridayToggle : public ParamControl {
  Q_OBJECT

public:
  FridayToggle(const QString &param, const QString &title, const QString &desc, const QString &icon,
               const QString &effect = "", QWidget *parent = nullptr);
  // the returned text is shown below the title, unless it's empty
  void setNote(std::function<QString()> get_note);
  void updateNote();
  void showEvent(QShowEvent *event) override;

private:
  std::function<QString()> note_getter;
  QLabel *note_label;
};

// The settings that only this fork has, grouped by what they change.
class TimpilotPanel : public QWidget {
  Q_OBJECT

public:
  explicit TimpilotPanel(QWidget *parent = nullptr);

private:
  void addGroup(const QString &title, const QList<QWidget *> &rows, const QString &hint = "");
  FridayToggle *addToggle(const QString &param, const QString &title, const QString &desc, const QString &icon, const QString &effect = "");
  void updateNotes();

  QStackedLayout *main_layout;
  QHBoxLayout *tabs_layout;
  QButtonGroup *tabs;
  QStackedWidget *groups;
  std::vector<FridayToggle *> toggles;
};

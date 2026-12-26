#include "selfdrive/ui/qt/offroad/timpilot.h"

#include <QAbstractItemView>
#include <QCoreApplication>
#include <QDebug>
#include <QFile>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QMap>
#include <QDir>
#include <QScroller>
#include <QSet>
#include <QListWidget>
#include <QProcess>
#include <QTextStream>

#include "common/params.h"

#include "selfdrive/ui/ui.h"
#include "selfdrive/ui/qt/widgets/input.h"
#include "selfdrive/ui/qt/tesla_theme.h"

DrivingModelSelectorControl::DrivingModelSelectorControl(QWidget *parent) : ButtonControl(
    tr("Driving Model"),
    tr("SELECT"),
    tr("Download, verify, compile, and install a signed driving model from happymaj11r. Install only while offroad."),
    "../assets/icons/friday_drive_mode.svg",
    parent) {
  process = new QProcess(this);
  process->setProcessChannelMode(QProcess::MergedChannels);
  connect(process, QOverload<int, QProcess::ExitStatus>::of(&QProcess::finished),
          this, &DrivingModelSelectorControl::processFinished);
  connect(process, &QProcess::readyRead, this, &DrivingModelSelectorControl::processOutput);
  connect(process, &QProcess::errorOccurred, this, &DrivingModelSelectorControl::processError);
  connect(this, &ButtonControl::clicked, this, &DrivingModelSelectorControl::selectModel);
  refresh();
}

void DrivingModelSelectorControl::showEvent(QShowEvent *event) {
  refresh();
  QFrame::showEvent(event);
}

QString DrivingModelSelectorControl::modelInUse() {
  const QString name = QString::fromStdString(params.get("DrivingModelNameV5"));
  return name.isEmpty() ? tr("Stock") : name;
}

void DrivingModelSelectorControl::refresh() {
  setValue(modelInUse());
  setDescription(tr("Source: happymaj11r/openpilot-models\nManifest and cache status are checked offroad."));
}

QString DrivingModelSelectorControl::openpilotRoot() const {
  if (QFile::exists("/data/openpilot/tools/model_selector.py")) {
    return "/data/openpilot";
  }

  const QString current_path = QDir::currentPath();
  if (QFile::exists(QDir(current_path).filePath("tools/model_selector.py"))) {
    return current_path;
  }

  QDir app_dir(QCoreApplication::applicationDirPath());
  if (app_dir.cdUp() && app_dir.cdUp() && QFile::exists(app_dir.filePath("tools/model_selector.py"))) {
    return app_dir.absolutePath();
  }

  return current_path;
}

QString DrivingModelSelectorControl::cacheRoot() const {
  const QString configured = qEnvironmentVariable("OPENPILOT_MODEL_CACHE");
  if (!configured.isEmpty()) {
    return configured;
  }
  return QFile::exists("/data") ? "/data/model-cache" : QDir(root).filePath(".model-cache");
}

QString DrivingModelSelectorControl::logPath(const QString &root_path) const {
  return QFile::exists("/data") ? "/data/model-selector.log" : QDir(root_path).filePath("model-selector.log");
}

void DrivingModelSelectorControl::startList() {
  operation = Operation::List;
  operation_output.clear();
  pending_output.clear();
  setEnabled(false);
  setValue(tr("Loading..."));
  process->setWorkingDirectory(root);
  process->start("python3", QStringList()
    << "tools/model_selector.py"
    << "--cache-root" << cacheRoot()
    << "list" << "--format" << "json" << "--offline");
}

void DrivingModelSelectorControl::startSync() {
  operation = Operation::Sync;
  operation_output.clear();
  pending_output.clear();
  setEnabled(false);
  setValue(tr("Syncing..."));
  process->setWorkingDirectory(root);
  process->start("python3", QStringList()
    << "tools/model_selector.py"
    << "--cache-root" << cacheRoot()
    << "sync" << "--format" << "json");
}

void DrivingModelSelectorControl::selectModel() {
  if (uiState()->scene.started || uiState()->engaged()) {
    ConfirmationDialog::alert(tr("Disengage and go offroad before installing a driving model."), this);
    return;
  }
  if (process->state() != QProcess::NotRunning) {
    return;
  }

  root = openpilotRoot();
  if (!QFile::exists(QDir(root).filePath("tools/model_selector.py"))) {
    ConfirmationDialog::alert(tr("Model selector is unavailable."), this);
    return;
  }
  log_file = logPath(root);
  startList();
}

// The dialog scrolls, so nothing of a long error gets cut off
static QString resultText(const QString &title, const QStringList &text, const QStringList &details = {}) {
  auto paragraph = [](const QStringList &lines) { return lines.join('\n').toHtmlEscaped().replace('\n', "<br>"); };
  QString html = QString("<p style='font-size: 60px;'>%1</p><p style='font-size: 48px;'>%2</p>").arg(paragraph({title}), paragraph(text));
  if (!details.isEmpty()) {
    html += tesla_theme::css("<p style='font-size: 36px; color: @muted;'>%1</p>").arg(paragraph(details));
  }
  return html;
}

void DrivingModelSelectorControl::startInstall(const QString &model_id, const QString &model_name) {
  if (uiState()->scene.started || uiState()->engaged()) {
    ConfirmationDialog::alert(tr("Disengage and go offroad before installing a driving model."), this);
    return;
  }

  pending_model_name = model_name;
  install_speed.clear();
  error_reason.clear();
  error_lines.clear();
  operation = Operation::Install;
  operation_output.clear();
  pending_output.clear();
  setEnabled(false);
  setValue(tr("Preparing..."));
  QStringList args = {"tools/model_selector.py", "--cache-root", cacheRoot()};
  if (model_id.isEmpty()) {
    args << "stock";
  } else {
    args << "install" << model_id << "--repo-root" << root << "--python-bin" << "python3";
  }
  process->setWorkingDirectory(root);
  process->start("python3", args);
}

void DrivingModelSelectorControl::writeLog(const QByteArray &output) {
  QFile log_file_handle(log_file);
  if (log_file_handle.open(QIODevice::WriteOnly | QIODevice::Append | QIODevice::Text)) {
    log_file_handle.write("\n--- model selector operation ---\n");
    log_file_handle.write(output);
    if (!output.endsWith('\n')) {
      log_file_handle.write("\n");
    }
  }
}

void DrivingModelSelectorControl::processOutput() {
  const QByteArray chunk = process->readAll();
  if (chunk.isEmpty()) {
    return;
  }

  operation_output += chunk;
  pending_output += chunk;
  while (true) {
    const int newline = pending_output.indexOf('\n');
    if (newline < 0) {
      break;
    }
    const QByteArray line = pending_output.left(newline).trimmed();
    pending_output.remove(0, newline + 1);
    if (!line.isEmpty()) {
      handleProgressLine(line);
    }
  }
}

void DrivingModelSelectorControl::handleProgressLine(const QByteArray &line) {
  const QString text = QString::fromUtf8(line).trimmed();
  if (text.startsWith("MODEL_PROGRESS ")) {
    const QStringList parts = text.split(' ', QString::SkipEmptyParts);
    if (parts.size() >= 4) {
      bool downloaded_ok = false;
      bool total_ok = false;
      const qint64 downloaded = parts[2].toLongLong(&downloaded_ok);
      const qint64 total = parts[3].toLongLong(&total_ok);
      if (downloaded_ok && total_ok && total > 0) {
        const int percent = qBound(0, static_cast<int>((downloaded * 100) / total), 100);
        setValue(tr("Downloading %1%").arg(percent));
      }
    }
    return;
  }

  if (operation == Operation::Install) {
    // shown in the result dialog, so a failure explains itself without reading the log
    const QString speed_prefix = "MODEL_SPEED ";
    const QString reason_prefix = "MODEL_ERROR ";
    const QString error_prefix = "MODEL_ERROR_LINE ";
    if (text.startsWith(speed_prefix)) {
      install_speed = text.mid(speed_prefix.size()).split(' ');
    } else if (text.startsWith(reason_prefix)) {
      error_reason = text.mid(reason_prefix.size());
    } else if (text.startsWith(error_prefix)) {
      error_lines << text.mid(error_prefix.size()).left(300);
    }
  }

  const QString status_prefix = "MODEL_STATUS ";
  if (!text.startsWith(status_prefix)) {
    return;
  }

  const QString status = text.mid(status_prefix.size()).trimmed();
  if (status.startsWith("downloading ")) {
    setValue(tr("Downloading %1...").arg(status.mid(QString("downloading ").size())));
  } else if (status.startsWith("retrying ")) {
    setValue(tr("Retrying..."));
  } else if (status.startsWith("verified ")) {
    setValue(tr("Verified %1").arg(status.mid(QString("verified ").size())));
  } else if (status == "validating") {
    setValue(tr("Validating model..."));
  } else if (status.startsWith("validated")) {
    setValue(tr("Validated %1").arg(status.mid(QString("validated").size()).trimmed()));
  } else if (status.startsWith("compiling ")) {
    setValue(tr("Compiling %1...").arg(status.mid(QString("compiling ").size())));
  } else if (status.startsWith("compiled ")) {
    setValue(tr("Compiled %1").arg(status.mid(QString("compiled ").size())));
  } else if (status == "activating") {
    setValue(tr("Activating model..."));
  } else if (status.startsWith("using_cached")) {
    setValue(tr("Using cached model..."));
  }
}

QStringList DrivingModelSelectorControl::speedText() const {
  if (install_speed.size() != 3) {
    return {};
  }
  const double speed = install_speed[0].toDouble();
  QStringList text = {tr("One frame takes %1 ms on this device, the limit is %2 ms.").arg(install_speed[0], install_speed[1])};
  if (speed > install_speed[2].toDouble() && speed <= install_speed[1].toDouble()) {
    text << tr("That is close to the limit. Models below %1 ms are recommended for driving.").arg(install_speed[2]);
  }
  return text;
}

QString DrivingModelSelectorControl::errorText() const {
  // the reasons are from tools/model_selector.py
  const QMap<QString, QString> texts = {
    {"download", tr("The download failed. Check the internet connection and try again.")},
    {"space", tr("There is not enough free storage.")},
    {"memory", tr("The device ran out of memory while preparing the model. Restart it and try again.")},
    {"unsupported", tr("This model doesn't work with this version of openpilot.")},
    {"compile", tr("The model could not be compiled for this device.")},
    {"slow", tr("This model is too slow on this device, so it isn't used.")},
    {"busy", tr("Another model is still being installed.")},
  };
  return texts.value(error_reason, tr("Something unexpected went wrong."));
}

void DrivingModelSelectorControl::processFinished(int exit_code, QProcess::ExitStatus exit_status) {
  processOutput();
  if (!pending_output.isEmpty()) {
    handleProgressLine(pending_output.trimmed());
  }
  pending_output.clear();
  const QByteArray output = operation_output;
  writeLog(output);
  operation_output.clear();
  const Operation finished_operation = operation;
  operation = Operation::None;

  if (finished_operation == Operation::Sync) {
    if (exit_status == QProcess::NormalExit && exit_code == 0) {
      startList();
    } else {
      setEnabled(true);
      setValue(tr("Unavailable"));
      ConfirmationDialog::alert(tr("Unable to sync model list. Log: %1").arg(log_file), this);
    }
    return;
  }

  if (finished_operation == Operation::List) {
    if (exit_status != QProcess::NormalExit || exit_code != 0) {
      startSync();
      return;
    }

    QJsonParseError parse_error;
    const QJsonDocument doc = QJsonDocument::fromJson(output, &parse_error);
    if (parse_error.error != QJsonParseError::NoError || !doc.isArray()) {
      setEnabled(true);
      setValue(tr("Unavailable"));
      ConfirmationDialog::alert(tr("Model list response was invalid. Log: %1").arg(log_file), this);
      return;
    }

    const QJsonArray models = doc.array();
    if (models.isEmpty()) {
      setEnabled(true);
      setValue(tr("No models"));
      ConfirmationDialog::alert(tr("No installable driving models were found."), this);
      return;
    }

    const QJsonObject manifest = models.first().toObject();
    const QString source = manifest["source"].toString();
    const QString manifest_updated_at = manifest["manifest_updated_at"].toString();
    const QString manifest_error = manifest["manifest_error"].toString();
    QString status_description = tr("Source: %1\nManifest: %2").arg(source, manifest_updated_at);
    if (!manifest_error.isEmpty()) {
      status_description += tr("\nLast sync error: %1").arg(manifest_error);
    }
    setDescription(status_description);

    // the built-in model stays on top, the others are sorted by their date
    const QString stock_label = tr("Stock");
    QStringList labels = {stock_label};
    QMap<QString, QString> ids_by_label = {{stock_label, ""}};
    QMap<QString, QString> names_by_label = {{stock_label, stock_label}};
    QSet<QString> too_slow;
    QString current_label = stock_label;
    const QString current_id = QString::fromStdString(params.get("DrivingModelV5"));
    for (const QJsonValue &value : models) {
      const QJsonObject model = value.toObject();
      const QString id = model["id"].toString();
      const QString name = model["name"].toString(id);
      const QString size_mb = QString::number(model["size_mb"].toDouble(), 'f', 1);
      const QString added_at = model["added_at"].toString();
      const bool compiled = model["compiled"].toBool();
      const bool cached = model["cached"].toBool();
      const bool slow = model["too_slow"].toBool();
      const QString state = slow ? tr("too slow") : compiled ? tr("offline ready") : cached ? tr("downloaded") : tr("online");
      QString label = QString("%1 (%2, %3 MB, %4)").arg(name, added_at, size_mb, state);
      if (ids_by_label.contains(label)) {
        label += QString(" [%1]").arg(id);
      }
      labels.append(label);
      ids_by_label[label] = id;
      names_by_label[label] = name;
      if (slow) {
        too_slow.insert(label);
      }
      if (id == current_id || model["active"].toBool()) {
        current_label = label;
      }
    }

    setEnabled(true);
    const QString selection = MultiOptionDialog::getSelection(tr("Select Driving Model"), labels, current_label, this);
    if (selection.isEmpty()) {
      refresh();
      return;
    }

    const QString model_id = ids_by_label.value(selection);
    const QString model_name = names_by_label.value(selection);
    QString prompt = tr("Install %1? openpilot will restart after installation.").arg(model_name);
    if (model_id.isEmpty()) {
      prompt = tr("Go back to the built-in model? openpilot will restart.");
    } else if (too_slow.contains(selection)) {
      prompt = tr("%1 was too slow on this device. Compile it and measure it again?").arg(model_name);
    }
    if (!ConfirmationDialog::confirm(prompt, model_id.isEmpty() ? tr("Select") : tr("Install"), this)) {
      refresh();
      return;
    }
    startInstall(model_id, model_name);
    return;
  }

  if (finished_operation == Operation::Install) {
    setEnabled(true);
    if (exit_status == QProcess::NormalExit && exit_code == 0) {
      params.putBool("OnroadCycleRequested", true);
      refresh();
      ConfirmationDialog::rich(resultText(tr("Installed %1").arg(pending_model_name), speedText()), this);
    } else {
      setValue(tr("Failed"));
      const QString version = QString::fromStdString(params.get("GitBranch") + " " + params.get("GitCommit").substr(0, 7));
      ConfirmationDialog::rich(resultText(tr("%1 could not be installed").arg(pending_model_name),
                                          QStringList{errorText()} + speedText() + QStringList{tr("Model in use: %1").arg(modelInUse())},
                                          QStringList{version} + error_lines), this);
    }
  }
}

void DrivingModelSelectorControl::processError(QProcess::ProcessError error) {
  if (error != QProcess::FailedToStart || operation == Operation::None) {
    return;
  }
  operation = Operation::None;
  setEnabled(true);
  setValue(tr("Unavailable"));
  ConfirmationDialog::alert(tr("Unable to start model selector: %1").arg(process->errorString()), this);
}

static QStringList get_list(const char* path)
{
  QStringList stringList;
  QFile textFile(path);
  if (!textFile.exists()) {
    qDebug() << "Cars file not found, generating...";

    QFile allCarsCheck("/data/openpilot/selfdrive/car/top_tmp/AllCars");
    if (!allCarsCheck.exists()) {
      qDebug() << "AllCars file not found, generating AllCars first...";

      QProcess process;
      process.setWorkingDirectory("/data/openpilot");
      process.start("python3", QStringList() << "opendbc_repo/opendbc/car/fingerprints.py");
      process.waitForFinished(8000);

      if (process.exitCode() == 0) {
        QString output = process.readAllStandardOutput();

        QFile allCarsFile("/data/openpilot/selfdrive/car/top_tmp/AllCars");
        if (allCarsFile.open(QIODevice::WriteOnly | QIODevice::Text)) {
          QTextStream out(&allCarsFile);
          out << output;
          allCarsFile.close();
          qDebug() << "AllCars file generated successfully";
        } else {
          qDebug() << "Failed to write AllCars file";
          return stringList;
        }
      } else {
        qDebug() << "fingerprints.py failed with exit code:" << process.exitCode();
        return stringList;
      }
    } else {
      qDebug() << "AllCars file exists, skipping generation";
    }
    qDebug() << "Generating Cars file from AllCars...";
    QProcess forceProcess;
    forceProcess.setWorkingDirectory("/data/openpilot");
    forceProcess.start("python3", QStringList() << "force_car_recognition.py");
    forceProcess.waitForFinished(2000);

    if (forceProcess.exitCode() != 0) {
      qDebug() << "force_car_recognition.py failed";
    } else {
      qDebug() << "Cars file generated successfully";
    }
  }

  if (textFile.open(QIODevice::ReadOnly)) {
    QTextStream textStream(&textFile);
    while (true) {
      QString line = textStream.readLine();
      if (line.isNull())
        break;
      else
        stringList.append(line);
    }
  }

  return stringList;
}

ForceCarRecognition::ForceCarRecognition(QWidget* parent): QWidget(parent) {

  QVBoxLayout* main_layout = new QVBoxLayout(this);
  main_layout->setMargin(20);
  main_layout->setSpacing(20);

  QPushButton* back = new QPushButton(tr("Back"));
  back->setObjectName("backBtn");
  back->setFixedSize(500, 100);
  connect(back, &QPushButton::clicked, [=]() { emit backPress(); });
  main_layout->addWidget(back, 0, Qt::AlignLeft);

  QListWidget* list = new QListWidget(this);
  list->setStyleSheet(tesla_theme::css("QListView {padding: 40px; background-color: @card; border: none; border-radius: 20px; height: 140px; color: @text;} QListView::item{height: 100px}"));
  QScroller::grabGesture(list->viewport(), QScroller::LeftMouseButtonGesture);
  list->setVerticalScrollMode(QAbstractItemView::ScrollPerPixel);

  list->addItem(tr("[-Not selected-]"));

  QStringList items = get_list("/data/openpilot/selfdrive/car/top_tmp/Cars");
  list->addItems(items);
  list->setCurrentRow(0);

  QString set = QString::fromStdString(Params().get("CarModel"));

  int index = 0;
  for (QString item : items) {
    if (set == item) {
        list->setCurrentRow(index + 1);
        break;
    }
    index++;
  }

  QObject::connect(list, QOverload<QListWidgetItem*>::of(&QListWidget::itemClicked),
    [=](QListWidgetItem* item){

    if (list->currentRow() == 0)
        Params().remove("CarModel");
    else
        Params().put("CarModel", list->currentItem()->text().toStdString());

    emit selectedCar();
    });

  main_layout->addWidget(list);
}

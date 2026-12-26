#include "selfdrive/ui/qt/onroad/model.h"
#include "selfdrive/ui/qt/tesla_theme.h"
#include "selfdrive/ui/qt/util.h"

#include <algorithm>
#include <cmath>

constexpr int CLIP_MARGIN = 500;
constexpr float MIN_DRAW_DISTANCE = 10.0;
constexpr float MAX_DRAW_DISTANCE = 100.0;
static int get_path_length_idx(const cereal::XYZTData::Reader &line, const float path_height) {
  const auto &line_x = line.getX();
  int max_idx = 0;
  for (int i = 1; i < line_x.size() && line_x[i] <= path_height; ++i) {
    max_idx = i;
  }
  return max_idx;
}

void ModelRenderer::draw(QPainter &painter, const QRect &rect_param) {
  surface_rect = rect_param;
  auto *s = uiState();
  auto &sm = *(s->sm);

  // Check if data is up-to-date
  if (sm.rcv_frame("liveCalibration") < s->scene.started_frame ||
      sm.rcv_frame("modelV2") < s->scene.started_frame) {
    return;
  }

  clip_region = surface_rect.adjusted(-CLIP_MARGIN, -CLIP_MARGIN, CLIP_MARGIN, CLIP_MARGIN);
  longitudinal_control = sm["carParams"].getCarParams().getOpenpilotLongitudinalControl();
  path_offset_z = sm["liveCalibration"].getLiveCalibration().getHeight()[0];
  camera_right_of_center = sm["modelExt"].getModelExt().getCameraRightOfCenter();

  painter.save();

  const auto &model = sm["modelV2"].getModelV2();
  const auto &radar_state = sm["radarState"].getRadarState();
  const auto &lead_one = radar_state.getLeadOne();

  update_model(model, lead_one);
  drawLaneLines(painter);
  drawPath(painter, surface_rect.height());

  if (longitudinal_control && sm.alive("radarState") && lead_one.getStatus()) {
    update_lead(lead_one, model.getPosition());
    drawLead(painter, lead_one);
  }

  painter.restore();
}

void ModelRenderer::update_lead(const cereal::RadarState::LeadData::Reader &lead_data, const cereal::XYZTData::Reader &line) {
  float z = line.getZ()[get_path_length_idx(line, lead_data.getDRel())];
  mapToScreen(lead_data.getDRel(), -lead_data.getYRel(), z + path_offset_z, &lead_vertex);
}

void ModelRenderer::update_model(const cereal::ModelDataV2::Reader &model, const cereal::RadarState::LeadData::Reader &lead) {
  const auto &model_position = model.getPosition();
  float max_distance = std::clamp(*(model_position.getX().end() - 1), MIN_DRAW_DISTANCE, MAX_DRAW_DISTANCE);

  // update lane lines
  const auto &lane_lines = model.getLaneLines();
  const auto &line_probs = model.getLaneLineProbs();
  int max_idx = get_path_length_idx(lane_lines[0], max_distance);
  for (int i = 0; i < std::size(lane_line_vertices); i++) {
    lane_line_probs[i] = line_probs[i];
    mapLineToPolygon(lane_lines[i], 0.025 * lane_line_probs[i], 0, &lane_line_vertices[i], max_idx);
  }

  // update road edges
  const auto &road_edges = model.getRoadEdges();
  const auto &edge_stds = model.getRoadEdgeStds();
  for (int i = 0; i < std::size(road_edge_vertices); i++) {
    road_edge_stds[i] = edge_stds[i];
    mapLineToPolygon(road_edges[i], 0.025, 0, &road_edge_vertices[i], max_idx);
  }

  // update path
  if (lead.getStatus()) {
    const float lead_d = lead.getDRel() * 2.;
    max_distance = std::clamp((float)(lead_d - fmin(lead_d * 0.35, 10.)), 0.0f, max_distance);
  }
  max_idx = get_path_length_idx(model_position, max_distance);
  mapLineToPolygon(model_position, 0.9, path_offset_z, &track_vertices, max_idx, false);
}

void ModelRenderer::drawLaneLines(QPainter &painter) {
  for (int i = 0; i < std::size(lane_line_vertices); ++i) {
    painter.setBrush(QColor::fromRgbF(1.0, 1.0, 1.0, std::clamp<float>(lane_line_probs[i], 0.0f, 0.8f)));
    painter.drawPolygon(lane_line_vertices[i]);
  }

  // road edges
  for (int i = 0; i < std::size(road_edge_vertices); ++i) {
    QColor edge_color(255, 190, 90);
    edge_color.setAlphaF(std::clamp<float>(1.0f - road_edge_stds[i], 0.0f, 0.62f));
    painter.setBrush(edge_color);
    painter.drawPolygon(road_edge_vertices[i]);
  }
}

// Blue while the system steers, white while it only watches
void ModelRenderer::drawPath(QPainter &painter, int height) {
  const auto *s = uiState();
  const bool steering = !s->scene.selfdrive_lost && !s->scene.steering_paused &&
                        ((*s->sm)["selfdriveState"].getSelfdriveState().getEnabled() || s->scene.alka_active);
  const QColor color = steering ? tesla_theme::blue() : QColor(255, 255, 255);

  QLinearGradient bg(0, height, 0, height * 0.45);
  bg.setColorAt(0, QColor(color.red(), color.green(), color.blue(), steering ? 190 : 70));
  bg.setColorAt(1, QColor(color.red(), color.green(), color.blue(), steering ? 60 : 20));
  painter.setBrush(bg);
  painter.drawPolygon(track_vertices);
}

// A marker under the car ahead with its distance, red while that car brakes
void ModelRenderer::drawLead(QPainter &painter, const cereal::RadarState::LeadData::Reader &lead_data) {
  // Two thresholds, so that the colour doesn't flicker
  lead_braking = lead_data.getALeadK() < (lead_braking ? -0.5f : -1.0f);
  const QColor color = lead_braking ? QColor(0xFF, 0x5A, 0x4F) : QColor(255, 255, 255);

  const float d_rel = lead_data.getDRel();
  const float sz = std::clamp((25 * 30) / (d_rel / 3 + 30), 15.0f, 30.0f) * 2.35f;
  const float x = std::clamp<float>(lead_vertex.x(), 130.f, surface_rect.width() - 130.f);
  const float y = std::min<float>(lead_vertex.y(), surface_rect.height() - sz - 100);

  const QPointF chevron[] = {{x, y}, {x + sz * 1.25, y + sz}, {x + sz * 1.25, y + sz + 14}, {x, y + sz * 0.55}, {x - sz * 1.25, y + sz + 14}, {x - sz * 1.25, y + sz}};
  painter.setPen(QPen(QColor(0, 0, 0, 90), 3));
  painter.setBrush(color);
  painter.drawPolygon(chevron, std::size(chevron));

  const QRectF label(x - 120, y + sz + 8, 240, 80);
  const QString text = QString::number(d_rel, 'f', 0) + " m";
  painter.setFont(InterFont(72, QFont::Bold));
  painter.setPen(QColor(0, 0, 0, 200));
  painter.drawText(label.translated(3, 3), Qt::AlignCenter, text);
  painter.setPen(color);
  painter.drawText(label, Qt::AlignCenter, text);
  painter.setPen(Qt::NoPen);
}

// Projects a point in car to space to the corresponding point in full frame image space.
bool ModelRenderer::mapToScreen(float in_x, float in_y, float in_z, QPointF *out) {
  Eigen::Vector3f input(in_x, in_y - camera_right_of_center, in_z);
  auto pt = car_space_transform * input;
  *out = QPointF(pt.x() / pt.z(), pt.y() / pt.z());
  return clip_region.contains(*out);
}

void ModelRenderer::mapLineToPolygon(const cereal::XYZTData::Reader &line, float y_off, float z_off,
                                     QPolygonF *pvd, int max_idx, bool allow_invert) {
  const auto line_x = line.getX(), line_y = line.getY(), line_z = line.getZ();
  QPointF left, right;
  pvd->clear();
  for (int i = 0; i <= max_idx; i++) {
    // highly negative x positions  are drawn above the frame and cause flickering, clip to zy plane of camera
    if (line_x[i] < 0) continue;

    bool l = mapToScreen(line_x[i], line_y[i] - y_off, line_z[i] + z_off, &left);
    bool r = mapToScreen(line_x[i], line_y[i] + y_off, line_z[i] + z_off, &right);
    if (l && r) {
      // For wider lines the drawn polygon will "invert" when going over a hill and cause artifacts
      if (!allow_invert && pvd->size() && left.y() > pvd->back().y()) {
        continue;
      }
      pvd->push_back(left);
      pvd->push_front(right);
    }
  }
}

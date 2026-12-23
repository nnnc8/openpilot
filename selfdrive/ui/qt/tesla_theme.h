#pragma once

#include <QColor>
#include <QString>

// The one place for the look of the UI. Painted widgets use the colors below, style sheets use css().
//
//   Color    black background, dark gray cards, white for what is selected or on. A normal state has no
//            color of its own: caution() and danger() are only for what needs attention, and blue() only
//            for the system assisting, on the road and in the trips.
//   Type     Cubic 11, a pixel font drawn on a grid of 12. Only use multiples of 12, or its pixels blur:
//            60 page title, 48 row title and buttons, 36 the rest and never smaller. It has a single weight,
//            and a made-up bold also blurs, so size and color carry the hierarchy.
//   Space    multiples of 8. Cards: radius 20 and no border. Buttons: radius 16, at least 96 high.
//   Buttons  gray. At most one per page is white, with black text.
namespace tesla_theme {

inline QColor background(int alpha = 255) { return QColor(0, 0, 0, alpha); }
inline QColor panel_solid(int alpha = 255) { return QColor(0x11, 0x14, 0x18, alpha); }       // cards
inline QColor panel_hover(int alpha = 255) { return QColor(0x24, 0x29, 0x2F, alpha); }       // buttons
inline QColor panel_pressed(int alpha = 255) { return QColor(0x34, 0x3B, 0x43, alpha); }
inline QColor divider(int alpha = 28) { return QColor(255, 255, 255, alpha); }

inline QColor text(int alpha = 255) { return QColor(0xF2, 0xF3, 0xF0, alpha); }
inline QColor text_muted(int alpha = 255) { return QColor(0xA3, 0xA9, 0xB0, alpha); }
inline QColor text_disabled(int alpha = 255) { return QColor(0x62, 0x68, 0x6F, alpha); }

inline QColor blue(int alpha = 255) { return QColor(122, 174, 206, alpha); }                 // full assistance
inline QColor blue_dark(int alpha = 255) { return QColor(73, 124, 156, alpha); }             // steering only

inline QColor accent() { return text(); }                                                    // selected, on, the main button
inline QColor accent_pressed() { return QColor(0xBF, 0xC2, 0xC0); }
inline QColor on_accent() { return background(); }

inline QColor caution(int alpha = 255) { return QColor(0xE0, 0xA9, 0x4A, alpha); }
inline QColor danger(int alpha = 255) { return QColor(0xE5, 0x5B, 0x5B, alpha); }            // text and icons
inline QColor danger_fill(int alpha = 255) { return QColor(201, 34, 49, alpha); }            // behind white text

// onroad only
inline QColor panel(int alpha = 190) { return QColor(4, 8, 18, alpha); }
inline QColor panel_border(int alpha = 150) { return QColor(122, 174, 206, alpha); }
inline QColor standby(int alpha = 255) { return QColor(108, 116, 130, alpha); }
inline QColor warning_yellow(int alpha = 255) { return caution(alpha); }
inline QColor warning_red(int alpha = 255) { return QColor(201, 34, 49, alpha); }

// Fills in the colors of a style sheet, e.g. "color: @muted;"
inline QString css(QString style) {
  const std::pair<const char *, QColor> colors[] = {
    {"@background", background()}, {"@card", panel_solid()},
    {"@button_pressed", panel_pressed()}, {"@button", panel_hover()},
    {"@text", text()}, {"@muted", text_muted()}, {"@disabled", text_disabled()},
    {"@accent_pressed", accent_pressed()}, {"@accent", accent()}, {"@on_accent", on_accent()},
    {"@caution", caution()}, {"@danger_fill", danger_fill()}, {"@danger", danger()},
  };
  for (const auto &[name, color] : colors) {
    style.replace(name, color.name());
  }
  return style.replace("@divider", "rgba(255, 255, 255, 28)");
}

}  // namespace tesla_theme

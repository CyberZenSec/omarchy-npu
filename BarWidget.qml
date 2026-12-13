import QtQuick
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui

BarWidget {
  id: root
  moduleName: "cyberzensec.npu"

  // Live telemetry state (also settable via `omarchy agent look plugin --set`).
  property bool autoRefresh: true
  property bool hexstatAvailable: true
  property string deviceName: ""
  property real npuBusy: 0
  property real hvxBusy: 0
  property real hmxBusy: 0
  property real clockMhz: 0
  property real nspTempC: -999
  property real powerW: -999
  property bool cdspOnline: false
  property bool popupOpen: false

  readonly property string hexstatBin: String(root.setting("hexstatPath", "hexstat") || "hexstat")
  readonly property int intervalMs: Math.max(500, Math.min(10000, Number(root.setting("intervalMs", 1000)) || 1000))
  readonly property bool hideWhenUnavailable: root.setting("hideWhenUnavailable", false) === true

  readonly property bool pollingEligible: root.autoRefresh
    && root.visible
    && !root.underFullscreen
    && (!root.bar || (!root.bar.barHidden && !root.bar.sessionLocked))

  onPollingEligibleChanged: {
    if (!pollingEligible) restartTimer.stop()
  }

  readonly property bool highLoad: npuBusy >= 80 || nspTempC >= 80
  readonly property bool activeLoad: npuBusy >= 50 || nspTempC >= 70
  readonly property string barLabel: {
    if (root.vertical || !root.hexstatAvailable) return "\u{F061A}"
    return "\u{F061A} " + Commons.I18n.formatNumber(Math.round(root.npuBusy), 0) + "%"
  }

  visible: !hideWhenUnavailable || hexstatAvailable
  implicitWidth: visible ? button.implicitWidth : 0
  implicitHeight: visible ? button.implicitHeight : 0

  function close() {
    popupOpen = false
  }

  function sanitizeText(raw, fallback) {
    var cleaned = String(raw || "").replace(/[\r\n\t<>]+/g, " ").replace(/\s+/g, " ").trim()
    if (!cleaned) return fallback || ""
    return cleaned.length > 48 ? cleaned.slice(0, 48) : cleaned
  }

  function safeNumber(v, lo, hi, fallback) {
    if (v === null || v === undefined) return fallback
    var n = Number(v)
    if (!isFinite(n)) return fallback
    if (n < lo) return lo
    if (n > hi) return hi
    return n
  }

  function applySampleLine(line) {
    if (!root.autoRefresh || !line || line.length > 4096) return
    try {
      var obj = JSON.parse(line)
      if (!obj || typeof obj !== "object") return
      root.hexstatAvailable = true
      if (obj.device) root.deviceName = root.sanitizeText(obj.device, "")
      root.cdspOnline = obj.cdsp_running === true
      root.npuBusy = safeNumber(obj.npu_busy_pct, 0, 100, 0)
      root.hvxBusy = safeNumber(obj.hvx_busy_pct, 0, 100, 0)
      root.hmxBusy = safeNumber(obj.hmx_busy_pct, 0, 100, 0)
      root.clockMhz = safeNumber(obj.cdsp_clk_mhz, 0, 5000, 0)
      root.nspTempC = safeNumber(obj.nsp_temp_c, -40, 150, -999)
      root.powerW = safeNumber(obj.battery_power_w, 0, 250, -999)
    } catch (e) {
      // Ignore malformed JSON lines
    }
  }

  Commons.Translations {
    id: strings
    directory: Qt.resolvedUrl("i18n")
  }

  Process {
    id: streamProc
    command: [root.hexstatBin, "--json", "--interval", String(root.intervalMs)]
    running: root.pollingEligible && !restartTimer.running
    stdout: SplitParser {
      onRead: function(line) { root.applySampleLine(line) }
    }
    onExited: function(exitCode) {
      if (exitCode === 127) root.hexstatAvailable = false
      if (root.pollingEligible) restartTimer.restart()
    }
  }

  Timer {
    id: restartTimer
    interval: 5000
    repeat: false
  }

  WidgetButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: root.barLabel
    dimmed: !root.hexstatAvailable || (!root.cdspOnline && root.npuBusy === 0 && !root.popupOpen)
    active: root.activeLoad
    activeColor: root.bar ? root.bar.urgent : Commons.Color.urgent
    tooltipText: root.popupOpen ? "" : (
      !root.hexstatAvailable
        ? strings.t("tooltip.missing")
        : strings.t("tooltip")
            .arg(Commons.I18n.formatNumber(Math.round(root.npuBusy), 0))
            .arg(Commons.I18n.formatNumber(Math.round(root.hvxBusy), 0))
            .arg(Commons.I18n.formatNumber(Math.round(root.hmxBusy), 0))
            .arg(root.nspTempC > -100 ? Commons.I18n.formatNumber(root.nspTempC, 1) : "—")
    )
    onPressed: function(mouseButton) {
      if (mouseButton === Qt.RightButton) {
        if (root.bar) root.bar.run("omarchy-launch-floating-terminal-with-presentation btop")
      } else {
        root.popupOpen = !root.popupOpen
      }
    }
  }

  PopupCard {
    id: popup
    anchorItem: root
    bar: root.bar
    owner: root
    open: root.popupOpen
    contentWidth: popup.fittedContentWidth(Style.space(276))
    contentHeight: popup.fittedContentHeight(column.implicitHeight)

    Column {
      id: column
      width: parent.width
      spacing: Style.spacing.lg

      // Header: NPU title + live CDSP status
      Item {
        width: parent.width
        height: Math.max(headerLeft.implicitHeight, statusText.implicitHeight)

        Row {
          id: headerLeft
          anchors.left: parent.left
          anchors.verticalCenter: parent.verticalCenter
          spacing: Style.spacing.md

          Text {
            textFormat: Text.PlainText
            anchors.verticalCenter: parent.verticalCenter
            text: "\u{F061A}"
            color: root.highLoad ? Commons.Color.urgent
              : (root.cdspOnline ? Commons.Color.accent : Util.alpha(Commons.Color.popups.text, 0.55))
            font.family: Style.font.family
            font.pixelSize: Style.font.icon
          }

          Text {
            textFormat: Text.PlainText
            anchors.verticalCenter: parent.verticalCenter
            text: strings.t("title")
            color: Commons.Color.popups.text
            font.family: Style.font.family
            font.pixelSize: Style.font.subtitle
            font.bold: true
          }
        }

        Text {
          id: statusText
          textFormat: Text.PlainText
          anchors.right: parent.right
          anchors.verticalCenter: parent.verticalCenter
          text: !root.hexstatAvailable
            ? strings.t("status.offline")
            : (root.cdspOnline ? strings.t("status.running") : strings.t("status.offline"))
          color: root.cdspOnline ? Commons.Color.accent : Util.alpha(Commons.Color.popups.text, 0.55)
          font.family: Style.font.family
          font.pixelSize: Style.font.bodySmall
        }
      }

      Text {
        textFormat: Text.PlainText
        visible: !root.hexstatAvailable
        text: strings.t("status.missing")
        color: Commons.Color.warning
        font.family: Style.font.family
        font.pixelSize: Style.font.bodySmall
        wrapMode: Text.Wrap
        width: parent.width
      }

      // Divider
      Rectangle {
        width: parent.width
        height: Style.spacing.hairline
        color: Util.alpha(Commons.Color.popups.text, 0.14)
        visible: root.hexstatAvailable
      }

      // Engines section: NPU Total, HVX Vector, HMX Matrix with animated bars
      Column {
        id: enginesCol
        width: parent.width
        spacing: Style.spacing.md
        visible: root.hexstatAvailable

        Text {
          textFormat: Text.PlainText
          text: strings.t("engines")
          color: Util.alpha(Commons.Color.popups.text, 0.6)
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
          font.bold: true
        }

        Repeater {
          model: 3
          delegate: Column {
            required property int index
            readonly property string label: index === 0 ? strings.t("npu")
              : (index === 1 ? strings.t("hvx") : strings.t("hmx"))
            readonly property real pct: index === 0 ? root.npuBusy
              : (index === 1 ? root.hvxBusy : root.hmxBusy)
            readonly property real ratio: Math.max(0, Math.min(1, pct / 100.0))
            readonly property bool urgent: pct >= 90
            readonly property bool warn: pct >= 70 && pct < 90

            width: enginesCol.width
            spacing: Style.spacing.xs

            Item {
              width: parent.width
              height: Math.max(engLabel.implicitHeight, engPct.implicitHeight)

              Text {
                id: engLabel
                textFormat: Text.PlainText
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                text: label
                color: Commons.Color.popups.text
                font.family: Style.font.family
                font.pixelSize: Style.font.bodySmall
                font.bold: index === 0
              }

              Text {
                id: engPct
                textFormat: Text.PlainText
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                text: strings.t("percent").arg(Commons.I18n.formatNumber(pct, 1))
                color: urgent ? Commons.Color.urgent
                  : (warn ? Commons.Color.warning : Commons.Color.popups.text)
                font.family: Style.font.family
                font.pixelSize: Style.font.bodySmall
                font.bold: index === 0 || urgent || warn
              }
            }

            Rectangle {
              width: parent.width
              height: Style.space(3)
              radius: Math.min(height / 2, Style.cornerRadius)
              color: Util.alpha(Commons.Color.popups.text, 0.1)

              Rectangle {
                width: Math.round(parent.width * ratio)
                height: parent.height
                radius: parent.radius
                color: urgent ? Commons.Color.urgent
                  : (warn ? Commons.Color.warning : Commons.Color.accent)

                Behavior on width {
                  NumberAnimation {
                    duration: Style.duration(180)
                    easing.type: Easing.Bezier
                    easing.bezierCurve: Style.easeOut
                  }
                }
              }
            }
          }
        }
      }

      // Divider
      Rectangle {
        width: parent.width
        height: Style.spacing.hairline
        color: Util.alpha(Commons.Color.popups.text, 0.14)
        visible: root.hexstatAvailable
      }

      // Telemetry section: Clock, NSP Temp, Power
      Column {
        id: telemetryCol
        width: parent.width
        spacing: Style.spacing.sm
        visible: root.hexstatAvailable

        Text {
          textFormat: Text.PlainText
          text: strings.t("telemetry")
          color: Util.alpha(Commons.Color.popups.text, 0.6)
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
          font.bold: true
        }

        Item {
          width: telemetryCol.width
          height: Math.max(clkLbl.implicitHeight, clkVal.implicitHeight) + Style.spacing.xxs

          Text {
            id: clkLbl
            textFormat: Text.PlainText
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            text: strings.t("clock")
            color: Util.alpha(Commons.Color.popups.text, 0.85)
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
          }

          Text {
            id: clkVal
            textFormat: Text.PlainText
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            text: strings.t("mhz").arg(Commons.I18n.formatNumber(root.clockMhz, 0))
            color: Commons.Color.popups.text
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
          }
        }

        Item {
          width: telemetryCol.width
          height: Math.max(tmpLbl.implicitHeight, tmpVal.implicitHeight) + Style.spacing.xxs
          readonly property bool hasTemp: root.nspTempC > -100
          readonly property bool isHot: hasTemp && root.nspTempC >= 80
          readonly property bool isWarm: hasTemp && root.nspTempC >= 65 && root.nspTempC < 80

          Text {
            id: tmpLbl
            textFormat: Text.PlainText
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            text: strings.t("temp")
            color: Util.alpha(Commons.Color.popups.text, 0.85)
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
          }

          Text {
            id: tmpVal
            textFormat: Text.PlainText
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            text: parent.hasTemp
              ? strings.t("tempC").arg(Commons.I18n.formatNumber(root.nspTempC, 1))
              : "—"
            color: parent.isHot ? Commons.Color.urgent
              : (parent.isWarm ? Commons.Color.warning : Commons.Color.popups.text)
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
            font.bold: parent.isHot || parent.isWarm
          }
        }

        Item {
          width: telemetryCol.width
          height: visible ? Math.max(pwrLbl.implicitHeight, pwrVal.implicitHeight) + Style.spacing.xxs : 0
          visible: root.powerW >= 0

          Text {
            id: pwrLbl
            textFormat: Text.PlainText
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            text: strings.t("power")
            color: Util.alpha(Commons.Color.popups.text, 0.85)
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
          }

          Text {
            id: pwrVal
            textFormat: Text.PlainText
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            text: strings.t("watts").arg(Commons.I18n.formatNumber(root.powerW, 2))
            color: Commons.Color.popups.text
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
          }
        }
      }

      // Subtle footer: hardware model + click hint
      Text {
        textFormat: Text.PlainText
        text: root.deviceName !== "" ? root.deviceName : strings.t("hint.click")
        color: Util.alpha(Commons.Color.popups.text, 0.45)
        font.family: Style.font.family
        font.pixelSize: Style.font.caption
        elide: Text.ElideRight
        width: parent.width
      }
    }
  }
}

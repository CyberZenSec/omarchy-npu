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
  property bool npuAvailable: true
  property bool missingHelper: false
  property string backendName: "auto"
  property string statusKey: "idle"
  property string deviceName: ""
  property real npuBusy: 0
  property var engines: []
  property real clockMhz: -1
  property string clockLabelKey: "clock"
  property real hclockMhz: -1
  property real maxClockMhz: -1
  property real tempC: -999
  property string tempLabelKey: "temp"
  property real powerW: -999
  property real memMb: -1
  property real jobsPerSec: -1
  property bool npuActive: false
  property bool popupOpen: false

  readonly property string hexstatBin: String(root.setting("hexstatPath", "hexstat") || "hexstat")
  readonly property string backendPref: String(root.setting("backend", "auto") || "auto")
  readonly property int intervalMs: Math.max(500, Math.min(10000, Number(root.setting("intervalMs", 1000)) || 1000))
  readonly property bool hideWhenUnavailable: root.setting("hideWhenUnavailable", false) === true

  readonly property string telemetryScript: {
    var url = String(Qt.resolvedUrl("telemetry.py"))
    return url.indexOf("file://") === 0 ? url.slice(7) : url
  }

  readonly property bool pollingEligible: root.autoRefresh
    && root.visible
    && !root.underFullscreen
    && (!root.bar || (!root.bar.barHidden && !root.bar.sessionLocked))

  onPollingEligibleChanged: {
    if (!pollingEligible) restartTimer.stop()
  }

  readonly property bool highLoad: npuBusy >= 80 || tempC >= 80
  readonly property bool activeLoad: npuBusy >= 50 || tempC >= 70
  readonly property bool hasTelemetry: clockMhz >= 0 || hclockMhz >= 0 || memMb >= 0 || jobsPerSec >= 0 || tempC > -100 || powerW >= 0

  readonly property string titleText: {
    if (backendName === "hexagon") return strings.t("title.hexagon")
    if (backendName === "intel_vpu") return strings.t("title.intel")
    if (backendName === "amdxdna") return strings.t("title.amd")
    if (backendName === "apple_ane") return strings.t("title.apple")
    return strings.t("title")
  }

  readonly property string statusTextValue: {
    if (missingHelper) return strings.t("status.missingHelper")
    if (!npuAvailable) return strings.t("status.unavailable")
    if (statusKey === "wedged") return strings.t("status.wedged")
    if (statusKey === "cdsp_active") return strings.t("status.cdspActive")
    if (statusKey === "cdsp_offline") return strings.t("status.cdspOffline")
    if (statusKey === "active" || npuActive) return strings.t("status.active")
    return strings.t("status.idle")
  }

  readonly property string barLabel: {
    if (root.vertical || !root.npuAvailable) return "\u{F061A}"
    return "\u{F061A} " + Commons.I18n.formatNumber(Math.round(root.npuBusy), 0) + "%"
  }

  readonly property string tipText: {
    if (root.popupOpen) return ""
    if (root.missingHelper) return strings.t("tooltip.missingHelper")
    if (!root.npuAvailable) return strings.t("tooltip.unavailable")
    var parts = [
      root.titleText + " " + strings.t("percent").arg(Commons.I18n.formatNumber(Math.round(root.npuBusy), 0))
    ]
    if (root.clockMhz > 0) {
      parts.push(strings.t("mhz").arg(Commons.I18n.formatNumber(Math.round(root.clockMhz), 0)))
    }
    if (root.tempC > -100) {
      parts.push(strings.t("tempC").arg(Commons.I18n.formatNumber(root.tempC, 1)))
    } else if (root.jobsPerSec > 0) {
      parts.push(strings.t("jobsRate").arg(Commons.I18n.formatNumber(root.jobsPerSec, root.jobsPerSec >= 10 ? 0 : 1)))
    } else if (root.memMb > 0) {
      parts.push(root.formatMemory(root.memMb))
    }
    return parts.join(" · ")
  }

  visible: !hideWhenUnavailable || npuAvailable
  implicitWidth: visible ? button.implicitWidth : 0
  implicitHeight: visible ? button.implicitHeight : 0

  function close() {
    popupOpen = false
  }

  function sanitizeText(raw, fallback) {
    var cleaned = String(raw || "").replace(/[\x00-\x1f\x7f<>]+/g, " ").replace(/\s+/g, " ").trim()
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

  function formatMemory(mb) {
    if (mb < 0) return "—"
    if (mb >= 1024) return strings.t("gib").arg(Commons.I18n.formatNumber(mb / 1024.0, 2))
    if (mb >= 10) return strings.t("mib").arg(Commons.I18n.formatNumber(mb, 0))
    return strings.t("mib").arg(Commons.I18n.formatNumber(mb, 1))
  }

  function engineDisplayLabel(entry) {
    if (!entry) return ""
    if (entry.id === "hvx") return strings.t("hvx")
    if (entry.id === "hmx") return strings.t("hmx")
    return sanitizeText(entry.label, "")
  }

  function applySampleLine(line) {
    if (!root.autoRefresh || !line || line.length > 8192) return
    try {
      var obj = JSON.parse(line)
      if (!obj || typeof obj !== "object") return

      root.backendName = sanitizeText(obj.backend, "none")
      root.npuAvailable = obj.available === true
      root.missingHelper = obj.missing_helper === true
      root.npuActive = obj.active === true
      root.statusKey = sanitizeText(obj.status, root.npuAvailable ? "idle" : "unavailable")
      root.deviceName = sanitizeText(obj.device, "")
      root.npuBusy = safeNumber(obj.npu_busy_pct, 0, 100, 0)
      root.clockMhz = safeNumber(obj.clock_mhz, 0, 10000, -1)
      root.clockLabelKey = obj.clock_label === "cdsp" ? "clock.cdsp" : "clock"
      root.hclockMhz = safeNumber(obj.hclock_mhz, 0, 10000, -1)
      root.maxClockMhz = safeNumber(obj.max_clock_mhz, 0, 10000, -1)
      root.tempC = safeNumber(obj.temp_c, -40, 150, -999)
      root.tempLabelKey = obj.temp_label === "nsp" ? "temp.nsp" : "temp"
      root.powerW = safeNumber(obj.power_w, 0, 250, -999)
      root.memMb = safeNumber(obj.mem_mb, 0, 1048576, -1)
      root.jobsPerSec = safeNumber(obj.jobs_per_sec, 0, 1000000, -1)

      var engList = []
      if (Array.isArray(obj.engines)) {
        for (var i = 0; i < obj.engines.length && i < 6; i++) {
          var e = obj.engines[i]
          if (!e || typeof e !== "object") continue
          var lbl = sanitizeText(e.label, "")
          var eid = sanitizeText(e.id, "")
          if (!lbl && !eid) continue
          engList.push({
            id: eid,
            label: lbl,
            pct: safeNumber(e.pct, 0, 100, 0)
          })
        }
      }
      root.engines = engList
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
    command: [
      "python3",
      root.telemetryScript,
      "--interval", String(root.intervalMs),
      "--backend", root.backendPref,
      "--hexstat", root.hexstatBin
    ]
    running: root.pollingEligible && !restartTimer.running
    stdout: SplitParser {
      onRead: function(line) { root.applySampleLine(line) }
    }
    onExited: function() {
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
    dimmed: !root.npuAvailable || (!root.npuActive && root.npuBusy < 0.5 && !root.popupOpen)
    active: root.activeLoad
    activeColor: root.bar ? root.bar.urgent : Commons.Color.urgent
    tooltipText: root.tipText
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
    contentWidth: popup.fittedContentWidth(Style.space(284))
    contentHeight: popup.fittedContentHeight(column.implicitHeight)

    Column {
      id: column
      width: parent.width
      spacing: Style.spacing.lg

      // Header: NPU title + live status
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
              : (root.npuActive ? Commons.Color.accent : Util.alpha(Commons.Color.popups.text, 0.55))
            font.family: Style.font.family
            font.pixelSize: Style.font.icon
          }

          Text {
            textFormat: Text.PlainText
            anchors.verticalCenter: parent.verticalCenter
            text: root.titleText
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
          text: root.statusTextValue
          color: root.npuActive ? Commons.Color.accent
            : ((root.missingHelper || root.statusKey === "wedged") ? Commons.Color.warning : Util.alpha(Commons.Color.popups.text, 0.55))
          font.family: Style.font.family
          font.pixelSize: Style.font.bodySmall
        }
      }

      // Helpful notice when Snapdragon lacks hexstat or no NPU device was found
      Text {
        textFormat: Text.PlainText
        visible: !root.npuAvailable
        text: root.missingHelper ? strings.t("notice.missingHelper") : strings.t("notice.unavailable")
        color: root.missingHelper ? Commons.Color.warning : Util.alpha(Commons.Color.popups.text, 0.7)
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
        visible: root.npuAvailable
      }

      // Engines / Utilization section
      Column {
        id: enginesCol
        width: parent.width
        spacing: Style.spacing.md
        visible: root.npuAvailable

        Text {
          textFormat: Text.PlainText
          text: root.engines.length > 0 ? strings.t("engines") : strings.t("utilization")
          color: Util.alpha(Commons.Color.popups.text, 0.6)
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
          font.bold: true
        }

        // Primary NPU Total bar
        Column {
          width: enginesCol.width
          spacing: Style.spacing.xs
          readonly property real ratio: Math.max(0, Math.min(1, root.npuBusy / 100.0))
          readonly property bool urgent: root.npuBusy >= 90
          readonly property bool warn: root.npuBusy >= 70 && root.npuBusy < 90

          Item {
            width: parent.width
            height: Math.max(totalLbl.implicitHeight, totalPct.implicitHeight)

            Text {
              id: totalLbl
              textFormat: Text.PlainText
              anchors.left: parent.left
              anchors.verticalCenter: parent.verticalCenter
              text: strings.t("npu")
              color: Commons.Color.popups.text
              font.family: Style.font.family
              font.pixelSize: Style.font.bodySmall
              font.bold: true
            }

            Text {
              id: totalPct
              textFormat: Text.PlainText
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              text: strings.t("percent").arg(Commons.I18n.formatNumber(root.npuBusy, 1))
              color: parent.parent.urgent ? Commons.Color.urgent
                : (parent.parent.warn ? Commons.Color.warning : Commons.Color.popups.text)
              font.family: Style.font.family
              font.pixelSize: Style.font.bodySmall
              font.bold: true
            }
          }

          Rectangle {
            width: parent.width
            height: Style.space(3)
            radius: Math.min(height / 2, Style.cornerRadius)
            color: Util.alpha(Commons.Color.popups.text, 0.1)

            Rectangle {
              width: Math.round(parent.width * parent.parent.ratio)
              height: parent.height
              radius: parent.radius
              color: parent.parent.urgent ? Commons.Color.urgent
                : (parent.parent.warn ? Commons.Color.warning : Commons.Color.accent)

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

        // Sub-engines (HVX/HMX on Hexagon, AIE Columns on AMD XDNA, Cores on Rockchip)
        Repeater {
          model: root.engines
          delegate: Column {
            required property var modelData
            readonly property real pct: Number(modelData.pct) || 0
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
                text: root.engineDisplayLabel(modelData)
                color: Commons.Color.popups.text
                font.family: Style.font.family
                font.pixelSize: Style.font.bodySmall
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
                font.bold: urgent || warn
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
        visible: root.hasTelemetry
      }

      // Telemetry section: Clock, H-Clock, Memory, Temp, Power (each row shown when present)
      Column {
        id: telemetryCol
        width: parent.width
        spacing: Style.spacing.sm
        visible: root.hasTelemetry

        Text {
          textFormat: Text.PlainText
          text: strings.t("telemetry")
          color: Util.alpha(Commons.Color.popups.text, 0.6)
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
          font.bold: true
        }

        // Primary NPU / CDSP Clock
        Item {
          width: telemetryCol.width
          height: visible ? Math.max(clkLbl.implicitHeight, clkVal.implicitHeight) + Style.spacing.xxs : 0
          visible: root.clockMhz >= 0

          Text {
            id: clkLbl
            textFormat: Text.PlainText
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            text: strings.t(root.clockLabelKey)
            color: Util.alpha(Commons.Color.popups.text, 0.85)
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
          }

          Text {
            id: clkVal
            textFormat: Text.PlainText
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            text: root.maxClockMhz > 0
              ? strings.t("mhzRange")
                  .arg(Commons.I18n.formatNumber(Math.round(root.clockMhz), 0))
                  .arg(Commons.I18n.formatNumber(Math.round(root.maxClockMhz), 0))
              : strings.t("mhz").arg(Commons.I18n.formatNumber(Math.round(root.clockMhz), 0))
            color: Commons.Color.popups.text
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
          }
        }

        // Secondary H-Clock (AMD XDNA)
        Item {
          width: telemetryCol.width
          height: visible ? Math.max(hclkLbl.implicitHeight, hclkVal.implicitHeight) + Style.spacing.xxs : 0
          visible: root.hclockMhz >= 0

          Text {
            id: hclkLbl
            textFormat: Text.PlainText
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            text: strings.t("hclock")
            color: Util.alpha(Commons.Color.popups.text, 0.85)
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
          }

          Text {
            id: hclkVal
            textFormat: Text.PlainText
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            text: strings.t("mhz").arg(Commons.I18n.formatNumber(Math.round(root.hclockMhz), 0))
            color: Commons.Color.popups.text
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
          }
        }

        // Resident / Allocated NPU Memory (Intel VPU, AMD XDNA)
        Item {
          width: telemetryCol.width
          height: visible ? Math.max(memLbl.implicitHeight, memVal.implicitHeight) + Style.spacing.xxs : 0
          visible: root.memMb >= 0

          Text {
            id: memLbl
            textFormat: Text.PlainText
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            text: strings.t("memory")
            color: Util.alpha(Commons.Color.popups.text, 0.85)
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
          }

          Text {
            id: memVal
            textFormat: Text.PlainText
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            text: root.formatMemory(root.memMb)
            color: Commons.Color.popups.text
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
          }
        }

        // Submission throughput (Apple ANE ane_stats)
        Item {
          width: telemetryCol.width
          height: visible ? Math.max(jobsLbl.implicitHeight, jobsVal.implicitHeight) + Style.spacing.xxs : 0
          visible: root.jobsPerSec >= 0

          Text {
            id: jobsLbl
            textFormat: Text.PlainText
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            text: strings.t("jobs")
            color: Util.alpha(Commons.Color.popups.text, 0.85)
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
          }

          Text {
            id: jobsVal
            textFormat: Text.PlainText
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            text: strings.t("jobsRate").arg(Commons.I18n.formatNumber(root.jobsPerSec, root.jobsPerSec >= 10 ? 0 : 1))
            color: Commons.Color.popups.text
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
          }
        }

        // Temperature (NSP / NPU thermal zone)
        Item {
          width: telemetryCol.width
          height: visible ? Math.max(tmpLbl.implicitHeight, tmpVal.implicitHeight) + Style.spacing.xxs : 0
          visible: root.tempC > -100
          readonly property bool isHot: root.tempC >= 80
          readonly property bool isWarm: root.tempC >= 65 && root.tempC < 80

          Text {
            id: tmpLbl
            textFormat: Text.PlainText
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            text: strings.t(root.tempLabelKey)
            color: Util.alpha(Commons.Color.popups.text, 0.85)
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
          }

          Text {
            id: tmpVal
            textFormat: Text.PlainText
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            text: strings.t("tempC").arg(Commons.I18n.formatNumber(root.tempC, 1))
            color: parent.isHot ? Commons.Color.urgent
              : (parent.isWarm ? Commons.Color.warning : Commons.Color.popups.text)
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
            font.bold: parent.isHot || parent.isWarm
          }
        }

        // Power draw (Hexagon & AMD XDNA)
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

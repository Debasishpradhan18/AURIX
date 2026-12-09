import QtQuick

Rectangle {
    id: root
    property string stateName: "STANDBY"
    property real amplitude: 0.0
    property bool reducedMotion: false

    width: 220
    height: 44
    radius: 22
    color: "#111829"
    border.color: stateName === "ERROR" ? "#EF4444"
                : stateName === "WAITING_FOR_APPROVAL" ? "#F59E0B"
                : stateName === "LEARNING" ? "#EC4899"
                : stateName === "SPEAKING" ? "#8B5CF6"
                : "#00F0FF"
    border.width: 1

    Row {
        anchors.centerIn: parent
        spacing: 10

        Rectangle {
            width: 12 + (root.reducedMotion ? 0 : Math.round(root.amplitude * 6))
            height: width
            radius: width / 2
            anchors.verticalCenter: parent.verticalCenter
            color: root.border.color
        }

        Text {
            text: "AURIX • " + root.stateName
            color: "#E6F1FF"
            font.pixelSize: 12
            font.bold: true
            anchors.verticalCenter: parent.verticalCenter
        }
    }
}

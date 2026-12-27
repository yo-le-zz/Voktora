// Mise en évidence du meilleur résultat de recherche.
import QtQuick

Rectangle {
    id: halo
    property color accent: "#7c9cf5"
    anchors.fill: parent
    anchors.margins: -5
    radius: 14
    color: "transparent"
    border.width: 3
    border.color: accent
    Rectangle { anchors.fill: parent; anchors.margins: -6; radius: 20; color: "transparent"
                border.width: 6; border.color: Qt.alpha(halo.accent, 0.35) }
    SequentialAnimation on opacity {
        running: halo.visible; loops: Animation.Infinite
        NumberAnimation { to: 0.45; duration: 550 }
        NumberAnimation { to: 1; duration: 550 }
    }
}

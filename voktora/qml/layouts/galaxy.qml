// Disposition « Galaxie » : projection 3D légère (sans Qt Quick 3D). Glisser : tourner ; molette : zoom ;
// flèches ou ZQSD : se déplacer ; clic sur une étoile : entrer dans le projet.
import QtQuick

Item {
    id: space
    property var c: hub.colors
    property real yaw: 0.5
    property real pitch: -0.25
    property real zoom: 1.0
    property real panX: 0
    property real panY: 0
    clip: true
    focus: true
    Component.onCompleted: forceActiveFocus()
    Keys.onPressed: (e) => {
        const step = 30
        if (e.key === Qt.Key_Left || e.key === Qt.Key_Q) panX += step
        else if (e.key === Qt.Key_Right || e.key === Qt.Key_D) panX -= step
        else if (e.key === Qt.Key_Up || e.key === Qt.Key_Z) zoom = Math.min(3, zoom * 1.1)
        else if (e.key === Qt.Key_Down || e.key === Qt.Key_S) zoom = Math.max(0.3, zoom / 1.1)
        else return
        e.accepted = true
    }
    Behavior on zoom { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }

    Repeater {                      // fond d'étoiles fixe
        model: 90
        Rectangle {
            required property int index
            x: (index * 137.5) % Math.max(1, space.width); y: (index * 89.3 + index * index) % Math.max(1, space.height)
            width: index % 7 === 0 ? 2 : 1; height: width; color: space.c.text; opacity: 0.18
        }
    }

    MouseArea {
        anchors.fill: parent
        property real lastX
        property real lastY
        onPressed: (e) => { lastX = e.x; lastY = e.y; space.forceActiveFocus() }
        onPositionChanged: (e) => {
            space.yaw += (e.x - lastX) * 0.006
            space.pitch = Math.max(-1.3, Math.min(1.3, space.pitch + (e.y - lastY) * 0.004))
            lastX = e.x; lastY = e.y
        }
        onWheel: (w) => space.zoom = Math.max(0.3, Math.min(3, space.zoom * (w.angleDelta.y > 0 ? 1.12 : 0.89)))
    }

    Repeater {
        model: projects
        delegate: Item {
            id: star
            required property string path
            required property string name
            required property string language
            required property string tint
            required property bool picked
            required property real gx
            required property real gy
            required property real gz
            readonly property real x1: gx * Math.cos(space.yaw) - gz * Math.sin(space.yaw)
            readonly property real z1: gx * Math.sin(space.yaw) + gz * Math.cos(space.yaw)
            readonly property real y2: gy * Math.cos(space.pitch) - z1 * Math.sin(space.pitch)
            readonly property real z2: gy * Math.sin(space.pitch) + z1 * Math.cos(space.pitch)
            readonly property real depth: 900 / (900 + z2)
            x: space.width / 2 + space.panX + x1 * depth * space.zoom
            y: space.height / 2 + space.panY + y2 * depth * space.zoom
            z: Math.round(1000 - z2)
            opacity: Math.max(0.35, Math.min(1, depth))

            Rectangle {
                id: core
                readonly property real d: (area.containsMouse ? 22 : 14) * star.depth * Math.sqrt(space.zoom)
                x: -d / 2; y: -d / 2; width: d; height: d; radius: d / 2
                color: star.tint
                Rectangle { anchors.centerIn: parent; width: parent.width * 2.6; height: width; radius: width / 2
                            color: star.tint; opacity: area.containsMouse ? 0.3 : 0.12 }
                Rectangle { anchors.centerIn: parent; width: parent.width + 10; height: width; radius: width / 2
                            color: "transparent"; border.width: 2; border.color: space.c.blue; visible: star.picked }
                MouseArea {
                    id: area
                    anchors.fill: parent; anchors.margins: -8
                    hoverEnabled: true
                    acceptedButtons: Qt.LeftButton | Qt.RightButton
                    onClicked: (e) => hub.click(star.path, e.button, e.modifiers)
                }
            }
            Text {
                anchors.horizontalCenter: core.horizontalCenter; anchors.top: core.bottom; anchors.topMargin: 6
                textFormat: Text.PlainText
                text: area.containsMouse && star.language !== "" ? star.name + " · " + star.language : star.name
                color: space.c.text; font.pixelSize: Math.max(9, 12 * star.depth)
            }
        }
    }
    Text { anchors.left: parent.left; anchors.bottom: parent.bottom; text: "Glisser : tourner · Molette ou ↑↓ : zoom · ←→ : se déplacer"
           color: space.c.overlay0; font.pixelSize: 11 }
}

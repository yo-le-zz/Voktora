// Disposition « Frise » : du plus récemment modifié au plus ancien.
import QtQuick
import QtQuick.Controls.Basic

ListView {
    id: line
    property var c: hub.colors
    orientation: ListView.Horizontal
    clip: true
    model: projects
    Connections { target: hub; function onChanged() { if (hub.spotlight) line.positionViewAtIndex(hub.bestIndex, ListView.Center) } }
    boundsBehavior: Flickable.StopAtBounds
    ScrollBar.horizontal: ScrollBar {}
    WheelHandler { onWheel: (w) => line.contentX = Math.max(0, Math.min(Math.max(0, line.contentWidth - line.width),
                                                               line.contentX - w.angleDelta.y)) }
    delegate: Item {
        id: mark
        required property int index
        required property string path
        required property string name
        required property string language
        required property string tint
                required property string icon
                required property bool best
        required property bool picked
        required property double stamp
        readonly property bool above: index % 2 === 0
        width: 140; height: line.height
        opacity: hub.spotlight && !best ? 0.35 : 1

        Rectangle { y: parent.height / 2; width: parent.width; height: 2; color: line.c.surface1 }
        Rectangle { x: 64; y: parent.height / 2 - 5; width: 12; height: 12; radius: 6; color: mark.tint }
        Rectangle { x: 69; y: mark.above ? parent.height / 2 - 34 : parent.height / 2 + 7; width: 2; height: 29; color: line.c.surface1 }
        Rectangle {
            x: 6; y: mark.above ? parent.height / 2 - 112 : parent.height / 2 + 36
            width: 128; height: 78; radius: 8
            color: area.containsMouse ? line.c.surface0 : line.c.mantle
            border.color: mark.picked ? line.c.blue : line.c.surface0
            Halo { visible: hub.spotlight && mark.best; accent: line.c.blue }
            Image { anchors.right: parent.right; anchors.bottom: parent.bottom; anchors.margins: 8; width: 18; height: 18; source: mark.icon; sourceSize: Qt.size(48, 48); fillMode: Image.PreserveAspectFit }
            Column {
                anchors.fill: parent; anchors.margins: 10; spacing: 5
                Text { width: parent.width; elide: Text.ElideRight; text: mark.name; textFormat: Text.PlainText
                       color: line.c.text; font.pixelSize: 13; font.weight: Font.DemiBold }
                Text { text: mark.stamp > 0 ? Qt.formatDate(new Date(mark.stamp * 1000), "d MMM yyyy") : "introuvable"
                       color: line.c.subtext0; font.pixelSize: 11 }
                Text { text: mark.language; textFormat: Text.PlainText; color: line.c.overlay0; font.pixelSize: 11 }
            }
            MouseArea {
                id: area
                anchors.fill: parent
                hoverEnabled: true
                acceptedButtons: Qt.LeftButton | Qt.RightButton
                onClicked: (e) => hub.click(mark.path, e.button, e.modifiers)
            }
        }
    }
}

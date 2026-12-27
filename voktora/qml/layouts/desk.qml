// Disposition « Bureau flottant » : fenêtres déplaçables, superposables, places mémorisées.
import QtQuick
import QtQuick.Controls.Basic

Item {
    id: desk
    property var c: hub.colors
    property int stackTop: 1

    Flickable {
        anchors.fill: parent
        clip: true
        contentWidth: Math.max(width, area.childrenRect.x + area.childrenRect.width + 40)
        contentHeight: Math.max(height, area.childrenRect.y + area.childrenRect.height + 40)
        boundsBehavior: Flickable.StopAtBounds
        ScrollBar.vertical: ScrollBar {}
        ScrollBar.horizontal: ScrollBar {}

        Item {
            id: area
            Repeater {
                model: projects
                delegate: Rectangle {
                    id: win
                    required property string path
                    required property string name
                    required property string where
                    required property string badge
                    required property string tint
                required property string icon
                required property bool best
                    required property bool picked
                    required property bool missing
                    required property int px
                    required property int py
                    x: px; y: py
                    width: 234; height: 112; radius: 10
                    color: desk.c.mantle
                    border.color: picked ? desk.c.blue : desk.c.surface1
                    opacity: hub.spotlight && !best ? 0.35 : 1
                    z: hub.spotlight && best ? 100000 : 0
                    Halo { visible: hub.spotlight && win.best; accent: desk.c.blue }

                    Rectangle {
                        width: parent.width; height: 30; radius: 10; color: desk.c.surface0
                        Image { x: 8; width: 16; height: 16; anchors.verticalCenter: parent.verticalCenter; source: win.icon; sourceSize: Qt.size(48, 48) }
                        Text { x: 28; width: parent.width - 40; anchors.verticalCenter: parent.verticalCenter
                               text: win.name; textFormat: Text.PlainText; elide: Text.ElideRight
                               color: desk.c.text; font.pixelSize: 13; font.weight: Font.DemiBold }
                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.SizeAllCursor
                            drag.target: win
                            drag.minimumX: 0; drag.minimumY: 0
                            onPressed: win.z = ++desk.stackTop
                            onReleased: hub.move(win.path, Math.round(win.x), Math.round(win.y))
                        }
                    }
                    Column {
                        x: 12; y: 40; width: parent.width - 24; spacing: 4
                        Text { width: parent.width; elide: Text.ElideMiddle; textFormat: Text.PlainText
                               text: win.missing ? "Dossier introuvable" : win.where
                               color: win.missing ? desk.c.red : desk.c.overlay0; font.pixelSize: 11 }
                        Text { text: win.badge; textFormat: Text.PlainText; color: desk.c.subtext0; font.pixelSize: 11 }
                    }
                    MouseArea {
                        anchors.fill: parent; anchors.topMargin: 30
                        acceptedButtons: Qt.LeftButton | Qt.RightButton
                        onPressed: win.z = ++desk.stackTop
                        onClicked: (e) => hub.click(win.path, e.button, e.modifiers)
                    }
                }
            }
        }
    }
    Button {
        id: tidy
        anchors.right: parent.right; anchors.bottom: parent.bottom; anchors.margins: 12; z: 10
        text: "Ranger les fenêtres"; onClicked: hub.arrange()
        leftPadding: 14; rightPadding: 14; implicitHeight: 34
        contentItem: Text { text: tidy.text; color: desk.c.text; font.pixelSize: 13; verticalAlignment: Text.AlignVCenter }
        background: Rectangle { radius: 8; color: tidy.hovered ? desk.c.surface0 : desk.c.mantle; border.color: desk.c.surface1 }
    }
}

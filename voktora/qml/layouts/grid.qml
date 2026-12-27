// Disposition « Cartes et liste ».
import QtQuick
import QtQuick.Controls.Basic

GridView {
    id: grid
    property var c: hub.colors
    objectName: "grid"
    clip: true
    model: projects
    readonly property int columns: hub.cards ? Math.max(1, Math.floor(width / 270)) : 1
    cellWidth: Math.floor(width / columns)
    cellHeight: hub.cards ? 132 : 58
    boundsBehavior: Flickable.StopAtBounds
    reuseItems: true
    ScrollBar.vertical: ScrollBar {}

    delegate: Item {
        id: cell
        required property string path
        required property string name
        required property string where
        required property string initial
        required property string tint
        required property string badge
        required property string group
        required property bool picked
        required property bool missing
        width: grid.cellWidth
        height: grid.cellHeight

        Rectangle {
            anchors.fill: parent
            anchors.rightMargin: 12; anchors.bottomMargin: hub.cards ? 12 : 6
            radius: 10
            color: mouse.containsMouse || cell.picked ? c.surface0 : c.mantle
            border.width: 1
            border.color: cell.picked ? c.blue : c.surface0

            MouseArea {
                id: mouse
                anchors.fill: parent
                hoverEnabled: true
                acceptedButtons: Qt.LeftButton | Qt.RightButton
                onClicked: (e) => {
                    if (e.button === Qt.RightButton) hub.menu(cell.path)
                    else if (e.modifiers & Qt.ControlModifier) hub.toggle(cell.path)
                    else hub.activate(cell.path)
                }
            }

            Rectangle {
                id: avatar
                x: 14
                y: hub.cards ? 16 : (parent.height - height) / 2
                width: hub.cards ? 40 : 32; height: width
                radius: 9
                color: Qt.alpha(cell.tint, 0.18)
                Text { anchors.centerIn: parent; text: cell.initial; textFormat: Text.PlainText
                       color: cell.tint; font.pixelSize: 16; font.weight: Font.DemiBold }
            }
            Column {
                x: avatar.x + avatar.width + 12
                y: hub.cards ? 18 : (parent.height - height) / 2
                width: parent.width - x - 44
                spacing: 3
                Text { width: parent.width; text: cell.name; textFormat: Text.PlainText; elide: Text.ElideRight
                       color: c.text; font.pixelSize: 14; font.weight: Font.DemiBold }
                Text { width: parent.width; textFormat: Text.PlainText; elide: Text.ElideMiddle
                       text: cell.missing ? "Dossier introuvable" : cell.where
                       color: cell.missing ? c.red : c.overlay0; font.pixelSize: 11 }
            }
            Text {
                visible: hub.cards
                anchors.left: parent.left; anchors.bottom: parent.bottom; anchors.margins: 14
                width: parent.width - 28; elide: Text.ElideRight; textFormat: Text.PlainText
                text: [cell.group, cell.badge].filter(s => s !== "").join("  ·  ")
                color: c.subtext0; font.pixelSize: 11
            }
            // Rond de sélection : un clic l'active et passe en mode sélection
            Rectangle {
                anchors.right: parent.right; anchors.rightMargin: 12
                y: hub.cards ? 12 : (parent.height - height) / 2
                width: 20; height: 20; radius: 10
                color: cell.picked ? c.blue : "transparent"
                border.width: 1.5
                border.color: cell.picked ? c.blue : c.overlay0
                opacity: hub.selecting || mouse.containsMouse || dot.containsMouse ? 1 : 0.35
                Text { anchors.centerIn: parent; visible: cell.picked; text: "✓"; color: c.base; font.pixelSize: 12 }
                MouseArea { id: dot; anchors.fill: parent; anchors.margins: -6; hoverEnabled: true
                            onClicked: hub.toggle(cell.path) }
            }
        }
    }

    Text {
        anchors.centerIn: parent
        visible: grid.count === 0
        text: hub.search === "" ? "Aucun projet pour l’instant" : "Aucun projet ne correspond"
        color: c.overlay0; font.pixelSize: 14
    }
}

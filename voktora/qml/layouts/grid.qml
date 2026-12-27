// Disposition « Cartes et liste ».
import QtQuick
import QtQuick.Controls.Basic

Item {
    id: holder
    property var c: hub.colors
    Loader {
        anchors.fill: parent
        sourceComponent: hub.cards ? cardsView : listView
    }

    Component {
        id: listView
        ListView {
            id: list
            Connections { target: hub; function onChanged() { if (hub.spotlight) list.positionViewAtIndex(hub.bestIndex, ListView.Contain) } }
            clip: true
            model: projects
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: ScrollBar {}
            section.property: "group"
            section.delegate: Item {
                id: head
                required property string section
                width: list.width - 12; height: section === "" ? 0 : 34
                visible: section !== ""
                Text { anchors.verticalCenter: parent.verticalCenter; textFormat: Text.PlainText
                       text: (hub.collapsed.indexOf(head.section) >= 0 ? "▸  " : "▾  ") + head.section
                       color: holder.c.subtext0; font.pixelSize: 12; font.weight: Font.DemiBold }
                MouseArea { anchors.fill: parent; onClicked: hub.collapse(head.section) }
            }
            delegate: Item {
                id: row
                required property string path
                required property string name
                required property string where
                required property string tint
                required property string icon
                required property bool best
                required property string badge
                required property string group
                required property string gkey
                required property bool picked
                required property bool missing
                readonly property bool folded: group !== "" && hub.collapsed.indexOf(group) >= 0
                width: list.width - 12; height: folded ? 0 : 52
                visible: !folded

                Rectangle {
                    id: card
                    width: row.width; height: 46; radius: hub.radius
                    color: area.containsMouse || row.picked ? holder.c.surface0 : holder.c.mantle
                    border.color: row.picked ? holder.c.blue : holder.c.surface0
                    z: area.drag.active ? 10 : 0
                    opacity: hub.spotlight && !row.best ? 0.35 : 1
                    Halo { visible: hub.spotlight && row.best; accent: holder.c.blue; anchors.margins: -1 }
                    Rectangle { x: 14; anchors.verticalCenter: parent.verticalCenter; width: 28; height: 28; radius: hub.radius
                                color: Qt.alpha(row.tint, 0.18)
                                Image { anchors.centerIn: parent; width: 18; height: 18; source: row.icon; sourceSize: Qt.size(48, 48); fillMode: Image.PreserveAspectFit } }
                    Text { x: 54; y: 6; width: parent.width - 200; elide: Text.ElideRight; textFormat: Text.PlainText
                           text: row.name; color: holder.c.text; font.pixelSize: 13; font.weight: Font.DemiBold }
                    Text { x: 54; y: 26; width: parent.width - 200; elide: Text.ElideMiddle; textFormat: Text.PlainText
                           text: row.missing ? "Dossier introuvable" : row.where
                           color: row.missing ? holder.c.red : holder.c.overlay0; font.pixelSize: 11 }
                    Text { anchors.right: parent.right; anchors.rightMargin: 46; anchors.verticalCenter: parent.verticalCenter
                           text: row.badge; textFormat: Text.PlainText; color: holder.c.subtext0; font.pixelSize: 11 }
                    MouseArea {
                        id: area
                        anchors.fill: parent
                        hoverEnabled: true
                        acceptedButtons: Qt.LeftButton | Qt.RightButton
                        drag.target: card
                        drag.axis: Drag.YAxis
                        property bool dragged: false
                        onPressed: dragged = false
                        onPositionChanged: if (drag.active) dragged = true
                        onReleased: (e) => {
                            if (!dragged) return
                            const p = card.mapToItem(list.contentItem, e.x, e.y)
                            const other = list.itemAt(10, p.y)
                            card.x = 0; card.y = 0
                            if (other && other !== row) hub.drop(row.path, other.gkey)
                        }
                        onClicked: (e) => { if (!dragged) hub.click(row.path, e.button, e.modifiers) }
                    }
                    Rectangle {
                        anchors.right: parent.right; anchors.rightMargin: 12; anchors.verticalCenter: parent.verticalCenter
                        width: 20; height: 20; radius: 10
                        color: row.picked ? holder.c.blue : "transparent"
                        border.width: 1.5; border.color: row.picked ? holder.c.blue : holder.c.overlay0
                        Text { anchors.centerIn: parent; visible: row.picked; text: "✓"; color: holder.c.base; font.pixelSize: 12 }
                        MouseArea { anchors.fill: parent; anchors.margins: -6; onClicked: hub.toggle(row.path) }
                    }
                }
            }
            Text { anchors.centerIn: parent; visible: list.count === 0; color: holder.c.overlay0; font.pixelSize: 14
                   text: hub.search === "" ? "Aucun projet pour l’instant" : "Aucun projet ne correspond" }
        }
    }

    Component {
        id: cardsView
        GridView {
    id: grid
    Connections { target: hub; function onChanged() { if (hub.spotlight) grid.positionViewAtIndex(hub.bestIndex, GridView.Contain) } }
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
        required property string icon
                required property bool best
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
            opacity: hub.spotlight && !cell.best ? 0.35 : 1
            Halo { visible: hub.spotlight && cell.best; accent: holder.c.blue }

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
                Image { anchors.centerIn: parent; width: parent.width * 0.6; height: width; source: cell.icon
                        sourceSize: Qt.size(64, 64); fillMode: Image.PreserveAspectFit }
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
    }
}

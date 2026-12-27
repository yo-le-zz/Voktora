// Disposition « Cockpit » : ↑↓ viser, Entrée ouvrir, Espace sélectionner, Menu ou clic droit pour les actions.
import QtQuick
import QtQuick.Controls.Basic

Item {
    id: deck
    property var c: hub.colors

    ListView {
        id: list
        width: parent.width * 0.58; height: parent.height - 22
        clip: true
        focus: true
        model: projects
        currentIndex: 0
        Connections { target: hub; function onChanged() { if (hub.spotlight) list.currentIndex = hub.bestIndex } }
        highlightMoveDuration: 0
        boundsBehavior: Flickable.StopAtBounds
        ScrollBar.vertical: ScrollBar {}
        Component.onCompleted: forceActiveFocus()
        Keys.onReturnPressed: if (currentItem) hub.activate(currentItem.path)
        Keys.onEnterPressed: if (currentItem) hub.activate(currentItem.path)
        Keys.onSpacePressed: if (currentItem) { const i = currentIndex; hub.toggle(currentItem.path); currentIndex = i }
        Keys.onMenuPressed: if (currentItem) hub.menu(currentItem.path)

        delegate: Rectangle {
            id: line
            required property int index
            required property string path
            required property string name
            required property string where
            required property string language
            required property string badge
            required property string tint
                required property string icon
                required property bool best
            required property bool picked
            required property bool missing
            required property double stamp
            width: list.width - 14; height: 28; radius: 4
            color: ListView.isCurrentItem ? deck.c.surface0 : "transparent"
            opacity: hub.spotlight && !best ? 0.35 : 1
            Text { x: 8; anchors.verticalCenter: parent.verticalCenter; color: line.picked ? deck.c.blue : deck.c.overlay0
                   text: line.picked ? "[x]" : String(line.index + 1).padStart(3, "0"); font.family: "monospace" }
            Image { x: 50; width: 15; height: 15; anchors.verticalCenter: parent.verticalCenter; source: line.icon; sourceSize: Qt.size(32, 32) }
            Halo { visible: hub.spotlight && line.best; accent: deck.c.blue; anchors.margins: 0; radius: 4 }
            Text { x: 72; width: parent.width - 190; anchors.verticalCenter: parent.verticalCenter; elide: Text.ElideRight
                   text: line.name; textFormat: Text.PlainText; color: deck.c.text; font.family: "monospace" }
            Text { anchors.right: parent.right; anchors.rightMargin: 8; anchors.verticalCenter: parent.verticalCenter
                   text: line.language; textFormat: Text.PlainText; color: line.tint; font.family: "monospace"; font.pixelSize: 11 }
            MouseArea {
                anchors.fill: parent
                acceptedButtons: Qt.LeftButton | Qt.RightButton
                onClicked: (e) => { list.currentIndex = line.index; list.forceActiveFocus(); hub.click(line.path, e.button, e.modifiers) }
            }
        }
    }

    Rectangle {
        anchors.left: list.right; anchors.right: parent.right; anchors.top: parent.top
        height: 190; radius: 8; color: deck.c.mantle; border.color: deck.c.surface0
        visible: list.currentItem !== null
        Column {
            anchors.fill: parent; anchors.margins: 16; spacing: 10
            Text { width: parent.width; elide: Text.ElideRight; textFormat: Text.PlainText; font.family: "monospace"
                   text: list.currentItem ? list.currentItem.name : ""; color: deck.c.blue; font.pixelSize: 18 }
            Text { width: parent.width; wrapMode: Text.WrapAnywhere; textFormat: Text.PlainText; font.family: "monospace"
                   text: list.currentItem ? (list.currentItem.missing ? "Dossier introuvable" : list.currentItem.path) : ""
                   color: deck.c.subtext0; font.pixelSize: 11 }
            Text { textFormat: Text.PlainText; font.family: "monospace"; color: deck.c.subtext0; font.pixelSize: 12
                   text: list.currentItem ? list.currentItem.badge : "" }
            Text { font.family: "monospace"; color: deck.c.overlay0; font.pixelSize: 11
                   text: list.currentItem && list.currentItem.stamp > 0
                         ? "modifié le " + Qt.formatDate(new Date(list.currentItem.stamp * 1000), "dd/MM/yyyy") : "" }
        }
    }
    Text { anchors.bottom: parent.bottom; text: "↑↓ viser · Entrée ouvrir · Espace sélectionner"
           color: deck.c.overlay0; font.pixelSize: 11; font.family: "monospace" }
}

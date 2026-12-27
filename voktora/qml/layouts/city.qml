// Disposition « Ville » : un bâtiment par projet, rangés par langage. Hauteur : nombre de fichiers ;
// fenêtres allumées : modification récente.
import QtQuick
import QtQuick.Controls.Basic

ListView {
    id: city
    property var c: hub.colors
    orientation: ListView.Horizontal
    spacing: 14
    clip: true
    model: projects
    Connections { target: hub; function onChanged() { if (hub.spotlight) city.positionViewAtIndex(hub.bestIndex, ListView.Center) } }
    boundsBehavior: Flickable.StopAtBounds
    ScrollBar.horizontal: ScrollBar {}
    section.property: "language"
    section.delegate: Item {
        required property string section
        width: 44; height: city.height
        Text { anchors.bottom: parent.bottom; anchors.bottomMargin: 46; x: 14; rotation: -90; transformOrigin: Item.BottomLeft
               text: section === "" ? "Autres" : section; textFormat: Text.PlainText
               color: city.c.overlay0; font.pixelSize: 12 }
    }
    delegate: Item {
        id: lot
        required property string path
        required property string name
        required property string tint
                required property string icon
                required property bool best
        required property bool picked
        required property int weight
        required property double stamp
        readonly property real age: (Date.now() / 1000 - stamp) / 86400
        readonly property real lit: age < 2 ? 0.9 : age < 14 ? 0.6 : age < 90 ? 0.3 : 0.08
        width: 76; height: city.height
        opacity: hub.spotlight && !best ? 0.35 : 1

        Rectangle {
            id: tower
            anchors.bottom: parent.bottom; anchors.bottomMargin: 40
            width: 64
            height: Math.min(lot.height - 70, 50 + Math.sqrt(lot.weight) * (lot.height - 120) / 20)
            color: area.containsMouse ? city.c.surface1 : city.c.surface0
            border.width: lot.picked ? 2 : 0; border.color: city.c.blue
            Rectangle { width: parent.width; height: 4; color: lot.tint }
            Image { anchors.horizontalCenter: parent.horizontalCenter; y: -30; width: 22; height: 22; source: lot.icon; sourceSize: Qt.size(48, 48); fillMode: Image.PreserveAspectFit }
            Halo { visible: hub.spotlight && lot.best; accent: city.c.blue; radius: 4 }
            Grid {
                x: 9; y: 14; columns: 3; spacing: 8
                Repeater {
                    model: Math.max(0, Math.floor((tower.height - 20) / 16)) * 3
                    Rectangle {
                        required property int index
                        width: 10; height: 8; radius: 1
                        readonly property bool on: ((index * 61 + lot.name.length * 17) % 100) < lot.lit * 100
                        color: on ? city.c.yellow : city.c.mantle
                    }
                }
            }
            MouseArea {
                id: area
                anchors.fill: parent
                hoverEnabled: true
                acceptedButtons: Qt.LeftButton | Qt.RightButton
                onClicked: (e) => hub.click(lot.path, e.button, e.modifiers)
            }
            ToolTip.visible: area.containsMouse
            ToolTip.text: lot.name + " — " + (lot.weight >= 400 ? "400 fichiers ou plus" : lot.weight + " fichiers")
        }
        Rectangle { anchors.bottom: parent.bottom; anchors.bottomMargin: 38; width: parent.width + 14; height: 2; color: city.c.surface1 }
        Text { anchors.bottom: parent.bottom; anchors.bottomMargin: 14; width: parent.width; elide: Text.ElideRight
               horizontalAlignment: Text.AlignHCenter; text: lot.name; textFormat: Text.PlainText
               color: city.c.text; font.pixelSize: 11 }
    }
}

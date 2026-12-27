// Écran des projets (Qt Quick). Toute la logique est dans ui_hub.py : « hub » (actions) et « projects » (modèle).
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

Rectangle {
    id: root
    property var c: hub.colors
    color: c.base

    function focusSearch() { search.forceActiveFocus(); search.selectAll() }

    component Btn: Button {
        id: btn
        property bool primary: false
        implicitHeight: 34
        leftPadding: 14; rightPadding: 14
        hoverEnabled: true
        contentItem: Text {
            text: btn.text; textFormat: Text.PlainText
            color: btn.primary ? root.c.base : root.c.text
            font.pixelSize: 13; font.weight: btn.primary ? Font.DemiBold : Font.Normal
            horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter
        }
        background: Rectangle {
            radius: 8
            color: btn.primary ? (btn.hovered ? root.c.lavender : root.c.blue)
                               : (btn.checked || btn.hovered ? root.c.surface0 : "transparent")
            border.width: btn.primary ? 0 : 1
            border.color: btn.checked || btn.activeFocus ? root.c.blue : root.c.surface0
        }
    }

    component Select: ComboBox {
        id: box
        implicitHeight: 34; implicitWidth: 180
        hoverEnabled: true
        contentItem: Text { text: box.displayText; textFormat: Text.PlainText; color: root.c.text; font.pixelSize: 13
                            leftPadding: 12; rightPadding: 24; elide: Text.ElideRight; verticalAlignment: Text.AlignVCenter }
        indicator: Text { text: "▾"; color: root.c.overlay0; x: box.width - 20; anchors.verticalCenter: parent.verticalCenter }
        background: Rectangle { radius: 8; color: box.hovered ? root.c.surface0 : root.c.mantle
                                border.color: box.activeFocus ? root.c.blue : root.c.surface0 }
        delegate: ItemDelegate {
            required property string modelData
            required property int index
            width: box.width; height: 30; highlighted: box.highlightedIndex === index
            contentItem: Text { text: modelData; textFormat: Text.PlainText; color: root.c.text; font.pixelSize: 13
                                verticalAlignment: Text.AlignVCenter }
            background: Rectangle { radius: 6; color: highlighted ? root.c.surface0 : "transparent" }
        }
        popup: Popup {
            y: box.height + 4; width: box.width; padding: 4
            contentItem: ListView { implicitHeight: contentHeight; clip: true; model: box.delegateModel
                                    currentIndex: box.highlightedIndex }
            background: Rectangle { radius: 8; color: root.c.mantle; border.color: root.c.surface0 }
        }
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 24
        spacing: 16

        RowLayout {
            spacing: 10
            Text { text: "Projets"; color: root.c.text; font.pixelSize: 24; font.weight: Font.DemiBold }
            Text { text: hub.count; color: root.c.overlay0; font.pixelSize: 14; Layout.alignment: Qt.AlignBaseline }
            Item { Layout.fillWidth: true }
            Btn { text: "Skins"; onClicked: hub.openSkins() }
            Btn { text: "Cloner"; onClicked: hub.clone() }
            Btn { text: "Importer"; onClicked: hub.importProject() }
            Btn { text: "Nouveau projet"; primary: true; onClicked: hub.create() }
        }

        RowLayout {
            spacing: 8
            TextField {
                id: search
                Layout.fillWidth: true
                implicitHeight: 34
                placeholderText: "Rechercher (nom, catégorie, organisation, tag)…"
                placeholderTextColor: root.c.overlay0
                color: root.c.text
                leftPadding: 12
                text: hub.search
                onTextEdited: hub.search = text
                Keys.onEscapePressed: { hub.search = "" }
                background: Rectangle {
                    radius: 8; color: root.c.mantle
                    border.color: search.activeFocus ? root.c.blue : root.c.surface0
                }
            }
            Select { visible: hub.layout === "grid"; model: hub.sortLabels; currentIndex: hub.sortIndex; onActivated: (i) => hub.sortIndex = i }
            Select { visible: hub.layout === "grid"; model: hub.groupLabels; currentIndex: hub.groupIndex; onActivated: (i) => hub.groupIndex = i }
            Btn { visible: hub.layout === "grid"; text: hub.cards ? "Liste" : "Cartes"; onClicked: hub.cards = !hub.cards }
            Btn { text: "Sélectionner"; checkable: true; checked: hub.selecting; onClicked: hub.selecting = !hub.selecting }
        }

        Loader {
            Layout.fillWidth: true
            Layout.fillHeight: true
            source: "layouts/" + hub.layout + ".qml"
        }

        RowLayout {
            visible: hub.selecting
            spacing: 8
            Text { text: hub.selectedCount + " sélectionné(s)"; color: root.c.text; font.pixelSize: 13 }
            Item { Layout.fillWidth: true }
            Btn { text: "Tout sélectionner"; onClicked: hub.selectAll() }
            Btn { text: "Annuler"; onClicked: hub.selecting = false }
            Btn { text: "Actions…"; primary: true; enabled: hub.selectedCount > 0; onClicked: hub.menu("") }
        }
    }
}

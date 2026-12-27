// Disposition « Galaxie » : projection 3D légère (sans Qt Quick 3D). Glisser le fond : tourner ; molette : zoom ;
// flèches ou ZQSD : se déplacer ; clic : entrer. En mode sélection, glisser une étoile la déplace.
import QtQuick
import QtQuick.Controls.Basic

Item {
    id: galaxy
    property var c: hub.colors
    property string focused: ""          // projet décrit par la fiche (dernier survolé)
    property var info: ({})
    readonly property string side: hub.prefs.panel
    onFocusedChanged: info = focused === "" ? ({}) : hub.details(focused)
    Connections { target: hub; function onChanged() {
        if (hub.spotlight) space.center()
        if (galaxy.focused !== "") galaxy.info = hub.details(galaxy.focused)
    } }

    component Btn: Button {
        id: btn
        implicitHeight: 28; leftPadding: 10; rightPadding: 10
        contentItem: Text { text: btn.text; color: galaxy.c.text; font.pixelSize: 12
                            horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter }
        background: Rectangle { radius: hub.radius; color: btn.hovered || btn.checked ? galaxy.c.surface0 : galaxy.c.mantle
                                border.color: btn.checked ? galaxy.c.blue : galaxy.c.surface0 }
    }

    Rectangle {
        id: panel
        visible: galaxy.side !== "hidden"
        width: visible ? 230 : 0
        height: parent.height
        x: galaxy.side === "right" ? parent.width - width : 0
        radius: hub.radius
        color: galaxy.c.mantle
        Column {
            anchors.fill: parent; anchors.margins: 14; spacing: 9
            Text { visible: galaxy.focused === ""; width: parent.width; wrapMode: Text.WordWrap
                   text: "Survolez une étoile pour voir ses informations."; color: galaxy.c.overlay0; font.pixelSize: 12 }
            Image { visible: galaxy.focused !== ""; width: 48; height: 48; source: galaxy.info.icon || ""
                    sourceSize: Qt.size(96, 96); fillMode: Image.PreserveAspectFit }
            Text { width: parent.width; elide: Text.ElideRight; textFormat: Text.PlainText; text: galaxy.info.name || ""
                   color: galaxy.c.text; font.pixelSize: 16; font.weight: Font.DemiBold }
            Text { width: parent.width; wrapMode: Text.WrapAnywhere; textFormat: Text.PlainText
                   text: galaxy.info.missing ? "Dossier introuvable" : (galaxy.info.path || "")
                   color: galaxy.info.missing ? galaxy.c.red : galaxy.c.overlay0; font.pixelSize: 11 }
            Text { visible: galaxy.focused !== ""; textFormat: Text.PlainText; color: galaxy.c.subtext0; font.pixelSize: 12
                   width: parent.width; wrapMode: Text.WordWrap
                   text: (galaxy.info.badge || "") + "\nModifié le " + (galaxy.info.modified || "")
                         + "\nFichiers : " + (galaxy.info.files || "") }
            Btn { visible: galaxy.focused !== ""; text: "Ouvrir"; onClicked: hub.click(galaxy.focused, Qt.LeftButton, 0) }
        }
    }

    Item {
        id: space
        x: galaxy.side === "left" ? panel.width + 8 : 0
        width: parent.width - (panel.visible ? panel.width + 8 : 0)
        height: parent.height - 36
        clip: true
        focus: true
        property real yaw: 0.5
        property real pitch: -0.25
        property real zoom: 1.0
        property real panX: 0
        property real panY: 0
        property string dragging: ""
        property real dragX: 0
        property real dragY: 0
        property var bestStar: null
        function center() {
            if (!bestStar) return
            panX = -bestStar.x1 * bestStar.depth * zoom
            panY = -bestStar.y2 * bestStar.depth * zoom
            galaxy.focused = bestStar.path
        }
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

        Canvas {                     // fond étoilé : peint une fois, densité réglable selon la machine
            id: sky
            anchors.fill: parent
            property int stars: hub.prefs.stars
            property color ink: galaxy.c.text
            onStarsChanged: requestPaint()
            onInkChanged: requestPaint()
            onPaint: {
                const g = getContext("2d")
                g.reset()
                g.fillStyle = ink
                for (let i = 1; i <= stars; i++) {
                    g.globalAlpha = 0.1 + (i % 9) * 0.035
                    const size = i % 23 === 0 ? 2.4 : i % 5 === 0 ? 1.6 : 1
                    g.fillRect((i * 0.754877 % 1) * width, (i * 0.569840 % 1) * height, size, size)
                }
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
                required property string tint
                required property string icon
                required property bool best
                required property bool picked
                required property real gx
                required property real gy
                required property real gz
                readonly property real x1: gx * Math.cos(space.yaw) - gz * Math.sin(space.yaw)
                readonly property real z1: gx * Math.sin(space.yaw) + gz * Math.cos(space.yaw)
                readonly property real y2: gy * Math.cos(space.pitch) - z1 * Math.sin(space.pitch)
                readonly property real z2: gy * Math.sin(space.pitch) + z1 * Math.cos(space.pitch)
                readonly property real depth: 900 / Math.max(200, 900 + z2)
                readonly property bool moving: space.dragging !== "" && (space.dragging === path || (picked && area.pickedDrag))
                readonly property bool glowing: hub.spotlight && best
                onBestChanged: if (best) space.bestStar = star
                Component.onCompleted: if (best) space.bestStar = star
                x: space.width / 2 + space.panX + x1 * depth * space.zoom + (moving ? space.dragX : 0)
                y: space.height / 2 + space.panY + y2 * depth * space.zoom + (moving ? space.dragY : 0)
                z: glowing ? 100000 : Math.round(1000 - z2)
                opacity: hub.spotlight && !best ? 0.2 : Math.max(0.35, Math.min(1, depth))

                Rectangle {
                    id: core
                    objectName: "star:" + star.name
                    readonly property real d: (star.glowing ? 54 : area.containsMouse ? 38 : 28) * star.depth * Math.sqrt(space.zoom)
                    x: -d / 2; y: -d / 2; width: d; height: d; radius: d / 2
                    color: galaxy.c.mantle
                    border.width: 2; border.color: star.tint
                    Rectangle { anchors.centerIn: parent; width: parent.width * (star.glowing ? 3.4 : 1.9); height: width
                                radius: width / 2; color: star.glowing ? galaxy.c.blue : star.tint
                                opacity: star.glowing ? 0.35 : area.containsMouse ? 0.25 : 0.1; z: -1 }
                    Image { anchors.centerIn: parent; width: parent.width * 0.62; height: width; source: star.icon
                            sourceSize: Qt.size(64, 64); fillMode: Image.PreserveAspectFit }
                    Rectangle { anchors.centerIn: parent; width: parent.width + 10; height: width; radius: width / 2
                                color: "transparent"; border.width: 2; border.color: galaxy.c.blue; visible: star.picked }
                    MouseArea {
                        id: area
                        anchors.fill: parent; anchors.margins: -4
                        hoverEnabled: true
                        acceptedButtons: Qt.LeftButton | Qt.RightButton
                        preventStealing: true
                        property point origin
                        property bool moved: false
                        property bool pickedDrag: false
                        onEntered: galaxy.focused = star.path
                        onPressed: (e) => { origin = mapToItem(space, e.x, e.y); moved = false }
                        onPositionChanged: (e) => {
                            if (!pressed || !hub.selecting) return
                            const p = mapToItem(space, e.x, e.y)
                            // l'étoile suit la souris : la zone bouge avec elle, d'où la mesure dans « space »
                            if (!moved && Math.abs(p.x - origin.x) + Math.abs(p.y - origin.y) < 6) return
                            moved = true
                            pickedDrag = star.picked
                            space.dragging = star.path
                            space.dragX = p.x - origin.x
                            space.dragY = p.y - origin.y
                        }
                        onReleased: (e) => {
                            if (!moved) return
                            // déplacement à l'écran ramené dans le repère de la galaxie (inverse des deux rotations)
                            const dx = space.dragX / (star.depth * space.zoom), dy = space.dragY / (star.depth * space.zoom)
                            const wy = dy * Math.cos(space.pitch), wz = -dy * Math.sin(space.pitch)
                            const target = star.path
                            space.dragging = ""; space.dragX = 0; space.dragY = 0; pickedDrag = false
                            hub.moveStar(target, dx * Math.cos(space.yaw) + wz * Math.sin(space.yaw), wy,
                                         -dx * Math.sin(space.yaw) + wz * Math.cos(space.yaw))
                        }
                        onClicked: (e) => { if (!moved) hub.click(star.path, e.button, e.modifiers) }
                    }
                }
                Text {
                    anchors.horizontalCenter: core.horizontalCenter; anchors.top: core.bottom; anchors.topMargin: 5
                    textFormat: Text.PlainText; text: star.name
                    color: galaxy.c.text; font.pixelSize: star.glowing ? 17 : Math.max(9, 12 * star.depth)
                    font.weight: star.glowing ? Font.Bold : Font.Normal
                }
            }
        }
    }

    Row {
        anchors.bottom: parent.bottom; anchors.left: space.left; spacing: 6
        Btn { text: "Fiche : " + ({left: "à gauche", right: "à droite", hidden: "masquée"})[galaxy.side]
              onClicked: hub.setPref("panel", ({left: "right", right: "hidden", hidden: "left"})[galaxy.side]) }
        Btn { text: "Fond : " + ({0: "aucun", 80: "léger", 300: "normal", 1200: "dense"})[hub.prefs.stars]
              onClicked: hub.setPref("stars", ({0: 80, 80: 300, 300: 1200, 1200: 0})[hub.prefs.stars]) }
        Btn { text: "Replacer les étoiles"; onClicked: hub.resetStars() }
        Text { anchors.verticalCenter: parent.verticalCenter; color: galaxy.c.overlay0; font.pixelSize: 11
               text: hub.selecting ? "Glissez une étoile pour la déplacer" : "« Sélectionner » pour déplacer les étoiles" }
    }
}

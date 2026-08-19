import QtQuick
import QtQuick.Layouts
import QtQuick.Controls
import Qt5Compat.GraphicalEffects
import RinUI
import ClassWidgets.Theme

Widget {
    id: root
    // 宽度可通过设置“组件宽度”自定义（默认 400）；直接绑定 Configs.data 以实时响应变更
    // （root.settings 是加载时快照，不响应更新）；不能用内容宽推导，否则与全幅 MouseArea 形成绑定循环
    implicitWidth: {
        var cfgs = Configs.data.plugins.configs["com.laoshui.voicehub"]
        return cfgs && cfgs.widget_width ? cfgs.widget_width : 400
    }

    property var songs: []
    property string displayDate: ""
    property string status: "loading"
    property var playbackState: ({ active: false })
    property bool inSong: playbackState && playbackState.active === true

    // 标题：播放窗口内直接显示当前歌曲，其余时间显示排期标题
    text: {
        if (inSong) {
            var seq = playbackState.seq || ""
            var total = playbackState.total || ""
            return "♪ #" + seq + "/" + total + " " + (playbackState.artist || "") + " - " + (playbackState.title || "")
        }
        return displayDate ? qsTr("VoiceHub广播站排期 | ") + displayDate : qsTr("VoiceHub广播站排期")
    }

    Connections {
        target: backend
        function onContentUpdated(newSongs, newDate, newStatus) {
            songs = newSongs
            displayDate = newDate
            status = newStatus
            pollPlayback()
        }
        function onPlaybackStateChanged() {
            pollPlayback()
        }
    }

    // 单击组件即可手动刷新；编辑模式下不拦截，保证可以拖动/选择组件
    MouseArea {
        anchors.fill: parent
        acceptedButtons: Qt.LeftButton
        enabled: !root.editMode
        onClicked: {
            if (backend && typeof backend.force_refresh === "function") {
                backend.force_refresh()
            }
        }
    }

    // 每秒轮询后端：到播放时间点时切换到歌词显示，否则显示排期
    Timer {
        id: playbackTimer
        interval: 1000
        repeat: true
        onTriggered: pollPlayback()
    }

    function pollPlayback() {
        if (!backend || typeof backend.get_playback_state !== "function") return
        try {
            var raw = backend.get_playback_state()
            playbackState = raw ? JSON.parse(raw) : ({ active: false })
        } catch (e) {
            playbackState = ({ active: false })
        }
    }

    // ============ 歌词视图（播放窗口内显示） ============
    Item {
        id: lyricView
        // 子项的 parent 是 Widget 根节点：宽度填满组件自适应，高度固定垂直居中，避免溢出
        width: parent.width
        height: root.miniMode ? 34 : 38
        y: (parent.height - height) / 2 + (root.inSong ? 0 : -14)
        clip: true
        // 向上退出：离开播放窗口时上移淡出，进入时从上落下淡入
        opacity: root.inSong ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: 220; easing.type: Easing.OutCubic } }
        Behavior on y { NumberAnimation { duration: 300; easing.type: Easing.InOutQuad } }

        // 跟踪当前歌曲，切换时触发淡入动画
        property string currentSongKey: (root.playbackState.title || "") + "|" + (root.playbackState.artist || "")
        property string prevSongKey: ""
        onCurrentSongKeyChanged: {
            if (prevSongKey !== "" && currentSongKey !== "" && currentSongKey !== prevSongKey) {
                songInAnim.restart()
            }
            prevSongKey = currentSongKey
        }

        Item {
            id: lyricContent
            anchors.fill: parent

            RowLayout {
                id: lyricRow
                anchors.fill: parent
                spacing: root.miniMode ? 0 : 10

                // 封面（仅普通模式显示，固定尺寸居中；clip 是矩形裁剪，圆角用 OpacityMask 蒙版实现）
                Rectangle {
                    id: coverBox
                    Layout.preferredWidth: 34
                    Layout.preferredHeight: 34
                    Layout.alignment: Qt.AlignVCenter
                    visible: !root.miniMode && root.playbackState.cover && coverImage.status === Image.Ready
                    radius: 8
                    color: Qt.alpha(Theme.currentTheme.colors.textSecondaryColor, 0.18)

                    Image {
                        id: coverImage
                        anchors.fill: parent
                        source: root.playbackState.cover || ""
                        fillMode: Image.PreserveAspectCrop
                        asynchronous: true
                        cache: true
                        layer.enabled: true
                        layer.effect: OpacityMask {
                            maskSource: Rectangle {
                                width: coverImage.width
                                height: coverImage.height
                                radius: 8
                            }
                        }
                    }
                }

                ColumnLayout {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    spacing: root.miniMode ? 0 : 1

                    Item { Layout.fillHeight: true }

                    // 迷你模式下标题隐藏，这里补充歌曲信息行
                    Text {
                        visible: root.miniMode
                        text: "♪ #" + (root.playbackState.seq || "") + "/" + (root.playbackState.total || "") + " " + (root.playbackState.artist || "") + " - " + (root.playbackState.title || "")
                        font.pointSize: 8
                        font.bold: true
                        wrapMode: Text.NoWrap
                        elide: Text.ElideRight
                        Layout.fillWidth: true
                        color: Theme.currentTheme.colors.textSecondaryColor
                    }

                    // 当前歌词行（主内容区，大号显示，切换时淡入）
                    Text {
                        id: lyricText
                        text: root.playbackState.lyric || ""
                        font.pointSize: root.miniMode ? 10 : 12
                        font.bold: true
                        wrapMode: Text.Wrap
                        maximumLineCount: root.miniMode ? 1 : 2
                        elide: Text.ElideRight
                        Layout.fillWidth: true
                        color: Theme.currentTheme.colors.textColor
                        onTextChanged: lyricFadeAnim.restart()

                        NumberAnimation {
                            id: lyricFadeAnim
                            target: lyricText
                            property: "opacity"
                            from: 0.25
                            to: 1
                            duration: 250
                            easing.type: Easing.OutCubic
                        }
                    }

                    // 副行：有译文显示译文，否则预览下一行歌词（次要色）
                    Text {
                        id: subLyricText
                        visible: text !== ""
                        text: {
                            var trans = root.playbackState.translation || ""
                            if (trans !== "") return trans
                            return root.playbackState.next || ""
                        }
                        font.pointSize: root.miniMode ? 7 : 8
                        wrapMode: Text.NoWrap
                        elide: Text.ElideRight
                        Layout.fillWidth: true
                        opacity: 0.75
                        color: Theme.currentTheme.colors.textSecondaryColor
                        onTextChanged: subFadeAnim.restart()

                        NumberAnimation {
                            id: subFadeAnim
                            target: subLyricText
                            property: "opacity"
                            from: 0.1
                            to: 0.75
                            duration: 250
                            easing.type: Easing.OutCubic
                        }
                    }

                    Item { Layout.fillHeight: true }
                }
            }
        }

        // 歌曲切换动画：淡入 + 轻微放大
        ParallelAnimation {
            id: songInAnim
            NumberAnimation { target: lyricContent; property: "opacity"; from: 0; to: 1; duration: 350; easing.type: Easing.OutCubic }
            NumberAnimation { target: lyricContent; property: "scale"; from: 0.96; to: 1; duration: 350; easing.type: Easing.OutCubic }
        }
    }

    // ============ 排期视图（非播放窗口时显示） ============
    Flickable {
        id: flickable
        width: parent.width
        height: root.miniMode ? 34 : 38
        y: (parent.height - height) / 2
        visible: !root.inSong
        contentWidth: width
        contentHeight: contentLayout.height
        clip: true
        interactive: true

        ColumnLayout {
            id: contentLayout
            width: parent.width
            spacing: 4

            Text {
                visible: status !== "success" || songs.length === 0
                text: {
                    if (status === "loading") return qsTr("正在加载排期...")
                    if (status === "error") return qsTr("网络连接异常\n10分钟后自动重试")
                    if (status === "no_schedule") return qsTr("暂无效排期\n单击组件可手动刷新")
                    if (status === "success") return qsTr("暂无歌曲")
                    return ""
                }
                font.pointSize: 14
                wrapMode: Text.Wrap
                Layout.fillWidth: true
                Layout.alignment: Qt.AlignHCenter
                Layout.topMargin: 16
                color: Theme.currentTheme.colors.textSecondaryColor
            }

            Repeater {
                model: status === "success" ? songs : 0
                delegate: Item {
                    Layout.fillWidth: true
                    Layout.preferredHeight: Math.max(24, songText.implicitHeight + 8)
                    Text {
                        id: songText
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.leftMargin: 8
                        anchors.verticalCenter: parent.verticalCenter
                        text: {
                            var s = modelData.song || {}
                            var seq = modelData.sequence || (index + 1)
                            return seq + ". " + (s.artist || qsTr("未知艺术家")) + " - " + (s.title || qsTr("未知歌曲")) + " - " + (s.requester || qsTr("未知"))
                        }
                        font.pointSize: 12
                        font.bold: true
                        wrapMode: Text.Wrap
                        color: Theme.currentTheme.colors.textColor
                        onImplicitHeightChanged: restartAnimTimer.restart()
                    }
                }
            }

            Text {
                visible: status === "success" && songs.length > 0
                text: qsTr("Supported by VoiceHub | LaoShui @ 2026")
                font.pointSize: 10
                horizontalAlignment: Text.AlignHCenter
                opacity: 0.7
                Layout.fillWidth: true
                Layout.topMargin: 10
                Layout.bottomMargin: 10
                color: Theme.currentTheme.colors.textSecondaryColor
            }
        }
    }

    Timer {
        id: restartAnimTimer
        interval: 500
        onTriggered: checkAndStartScroll()
    }

    SequentialAnimation {
        id: autoScrollAnim
        loops: Animation.Infinite
        NumberAnimation {
            id: scrollDown
            target: flickable
            property: "contentY"
            duration: 0
            easing.type: Easing.Linear
        }
        NumberAnimation {
            target: flickable
            property: "contentY"
            to: 0
            duration: 1000
            easing.type: Easing.InOutQuad
        }
    }

    function checkAndStartScroll() {
        autoScrollAnim.stop()
        flickable.contentY = 0
        if (status !== "success") return
        if (contentLayout.height > flickable.height) {
            var distance = contentLayout.height - flickable.height
            scrollDown.to = distance
            scrollDown.duration = Math.max(1000, distance * 50)
            autoScrollAnim.start()
        }
    }

    onHeightChanged: restartAnimTimer.restart()

    Component.onCompleted: {
        playbackTimer.start()
        pollPlayback()
    }
}
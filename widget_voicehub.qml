import QtQuick
import QtQuick.Layouts
import QtQuick.Controls
import RinUI
import ClassWidgets.Theme

Widget {
    id: root
    implicitWidth: 420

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
            return "♪ #" + seq + "/" + total + " " + (playbackState.artist || "") + " - " + (playbackState.title || "") + "（剩余 " + fmtTime(playbackState.remainingMs) + "）"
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

    function fmtTime(ms) {
        var s = Math.max(0, Math.round((ms || 0) / 1000))
        var m = Math.floor(s / 60); s = s % 60
        var h = Math.floor(m / 60); m = m % 60
        var ss = (s < 10 ? "0" : "") + s
        if (h > 0) return h + ":" + (m < 10 ? "0" : "") + m + ":" + ss
        return m + ":" + ss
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
        anchors.fill: parent
        clip: true
        visible: root.inSong

        RowLayout {
            anchors.fill: parent
            spacing: root.miniMode ? 0 : 12

            // 封面（仅普通模式显示，加载失败自动隐藏）
            Rectangle {
                id: coverBox
                Layout.preferredWidth: 56
                Layout.preferredHeight: 56
                Layout.alignment: Qt.AlignVCenter
                visible: !root.miniMode && root.playbackState.cover && coverImage.status === Image.Ready
                radius: 8
                color: Qt.alpha(Theme.currentTheme.colors.textSecondaryColor, 0.18)
                clip: true

                Image {
                    id: coverImage
                    anchors.fill: parent
                    source: root.playbackState.cover || ""
                    fillMode: Image.PreserveAspectCrop
                    asynchronous: true
                    cache: true
                }
            }

            ColumnLayout {
                Layout.fillWidth: true
                Layout.fillHeight: true
                spacing: root.miniMode ? 0 : 3

                Item { Layout.fillHeight: true }

                // 迷你模式下标题隐藏，这里补充歌曲信息行
                Text {
                    visible: root.miniMode
                    text: "♪ #" + (root.playbackState.seq || "") + "/" + (root.playbackState.total || "") + " " + (root.playbackState.artist || "") + " - " + (root.playbackState.title || "")
                    font.pointSize: 9
                    font.bold: true
                    wrapMode: Text.NoWrap
                    elide: Text.ElideRight
                    Layout.fillWidth: true
                    color: Theme.currentTheme.colors.textSecondaryColor
                }

                // 当前歌词行（主内容区，大号显示）
                Text {
                    id: lyricText
                    text: root.playbackState.lyric || ""
                    font.pointSize: root.miniMode ? 12 : 16
                    font.bold: true
                    wrapMode: Text.Wrap
                    maximumLineCount: root.miniMode ? 1 : 2
                    elide: Text.ElideRight
                    Layout.fillWidth: true
                    color: Theme.currentTheme.colors.textColor
                }

                // 歌词译文（次要色）
                Text {
                    visible: root.playbackState.translation !== undefined && root.playbackState.translation !== ""
                    text: root.playbackState.translation || ""
                    font.pointSize: root.miniMode ? 9 : 10
                    wrapMode: Text.Wrap
                    maximumLineCount: 1
                    elide: Text.ElideRight
                    Layout.fillWidth: true
                    Layout.topMargin: root.miniMode ? 0 : 2
                    color: Theme.currentTheme.colors.textSecondaryColor
                }

                Item { Layout.fillHeight: true }
            }
        }
    }

    // ============ 排期视图（非播放窗口时显示） ============
    Flickable {
        id: flickable
        anchors.fill: parent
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
                visible: root.playbackState.pastEnd === true && status === "success"
                text: {
                    var start = root.playbackState.startTime || ""
                    if (root.playbackState.debugTime) {
                        return qsTr("已过今日播放窗口：调试播放时间 %1 晚于窗口结束（固定开始时间 %2）。请把调试播放时间改到窗口范围内，或调早固定开始时间").arg(root.playbackState.debugTime).arg(start)
                    }
                    return qsTr("已过今日播放窗口（固定开始时间 %1）。可调早固定开始时间，或在设置中填写“调试播放时间”随时预览歌词").arg(start)
                }
                font.pointSize: 10
                wrapMode: Text.Wrap
                horizontalAlignment: Text.AlignHCenter
                Layout.fillWidth: true
                Layout.topMargin: 4
                color: Theme.currentTheme.colors.textSecondaryColor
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
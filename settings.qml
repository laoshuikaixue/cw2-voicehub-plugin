import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import RinUI
import ClassWidgets.Plugins

FluentPage {
    property var pluginId: "com.laoshui.voicehub"
    property var backend: PluginBackendBridge.get_backend(pluginId)
    property var settings: Configs.data.plugins.configs[pluginId]
    title: qsTr("VoiceHub 插件设置")

    // 保存配置：写入全局配置 + 同步插件运行时模型（Configs.setPlugin 不会更新插件内存，必须双写才能即时生效）
    function saveSetting(key, value) {
        Configs.setPlugin(pluginId, key, value)
        if (backend && typeof backend.update_runtime_config === "function") {
            backend.update_runtime_config(key, value)
        }
    }

    ColumnLayout {
        Layout.fillWidth: true
        spacing: 0

        SettingCard {
            Layout.fillWidth: true
            Layout.bottomMargin: 4
            title: qsTr("API 地址")
            description: qsTr("设置 VoiceHub API 的公开接口地址")
            ColumnLayout {
                spacing: 8
                TextField {
                    id: apiUrlField
                    Layout.preferredWidth: 420
                    Layout.fillWidth: true
                    text: (settings && settings.api_url) ? settings.api_url : "https://voicehub.lao-shui.top/api/songs/public"
                    placeholderText: "https://example.com/api/songs/public"
                    onTextEdited: saveSetting("api_url", text)
                    onEditingFinished: saveSetting("api_url", text)
                }
                Text {
                    text: qsTr("默认: https://voicehub.lao-shui.top/api/songs/public")
                    typography: Typography.Caption
                    color: Theme.currentTheme.colors.textSecondaryColor
                }
            }
        }

        SettingCard {
            Layout.fillWidth: true
            Layout.bottomMargin: 4
            title: qsTr("歌词显示")
            description: qsTr("启用后按排期时间线显示当前歌词")
            CheckBox {
                id: enableLyricsBox
                Layout.alignment: Qt.AlignRight
                checked: settings ? settings.enable_lyrics !== false : true
                onClicked: saveSetting("enable_lyrics", checked)
            }
        }

        SettingCard {
            Layout.fillWidth: true
            Layout.bottomMargin: 4
            title: qsTr("固定开始时间")
            description: qsTr("当天第一首排期歌曲开始播放的时间，支持 HH:mm 或 HH:mm:ss")
            TextField {
                id: startTimeField
                Layout.preferredWidth: 180
                Layout.fillWidth: false
                text: (settings && settings.broadcast_start_time) ? settings.broadcast_start_time : "12:20:00"
                placeholderText: "12:20:00"
                onTextEdited: saveSetting("broadcast_start_time", text)
                onEditingFinished: saveSetting("broadcast_start_time", text)
            }
        }

        SettingCard {
            Layout.fillWidth: true
            Layout.bottomMargin: 4
            title: qsTr("组件宽度")
            description: qsTr("自定义组件宽度（像素，150-1200），修改后即时生效")
            TextField {
                id: widthField
                Layout.preferredWidth: 120
                Layout.fillWidth: false
                text: settings && settings.widget_width ? String(settings.widget_width) : "400"
                validator: IntValidator { bottom: 150; top: 1200 }
                // 宽度仅失焦保存，避免输入中间态（如 "40"）生效导致组件闪窄
                onEditingFinished: saveSetting("widget_width", parseInt(text) || 400)
            }
        }

        SettingCard {
            Layout.fillWidth: true
            Layout.bottomMargin: 4
            title: qsTr("调试排期日期")
            description: qsTr("启用后组件会按指定日期加载排期")
            RowLayout {
                spacing: 8
                CheckBox {
                    id: debugDateBox
                    checked: settings ? settings.use_debug_schedule_date === true : false
                    onClicked: saveSetting("use_debug_schedule_date", checked)
                }
                TextField {
                    id: debugDateField
                    Layout.preferredWidth: 180
                    text: (settings && settings.debug_schedule_date) ? settings.debug_schedule_date : "1970-01-01"
                    placeholderText: "yyyy-MM-dd"
                    onTextEdited: saveSetting("debug_schedule_date", text)
                    onEditingFinished: saveSetting("debug_schedule_date", text)
                }
            }
        }

        SettingCard {
            Layout.fillWidth: true
            Layout.bottomMargin: 4
            title: qsTr("调试播放时间")
            description: qsTr("可选。填写虚拟时刻后，组件立即按该时刻显示对应歌词（随时预览），格式 yyyy-MM-dd HH:mm:ss 或 HH:mm:ss；留空则按实时时钟")
            TextField {
                id: debugTimeField
                Layout.preferredWidth: 280
                Layout.fillWidth: false
                text: (settings && settings.debug_playback_time) ? settings.debug_playback_time : ""
                placeholderText: "yyyy-MM-dd HH:mm:ss 或 HH:mm:ss"
                onTextEdited: saveSetting("debug_playback_time", text)
                onEditingFinished: saveSetting("debug_playback_time", text)
            }
        }

        SettingCard {
            Layout.fillWidth: true
            Layout.bottomMargin: 4
            title: qsTr("网易云音乐 Cookie")
            description: qsTr("可选。填写后获取网易云播放地址和时长时会携带 Cookie")
            TextField {
                id: cookieField
                Layout.fillWidth: true
                text: (settings && settings.netease_cookie) ? settings.netease_cookie : ""
                placeholderText: "MUSIC_U=...; ..."
                onTextEdited: saveSetting("netease_cookie", text)
                onEditingFinished: saveSetting("netease_cookie", text)
            }
        }

        RowLayout {
            Layout.fillWidth: true
            Layout.topMargin: 12
            spacing: 8

            Button {
                text: qsTr("测试连接")
                onClicked: testApiConnection()
            }
            Button {
                text: qsTr("手动刷新")
                onClicked: {
                    if (backend && typeof backend.force_refresh === "function") {
                        backend.force_refresh()
                        floatLayer.createInfoBar({ title: qsTr("已刷新"), text: qsTr("排期刷新已触发"), severity: Severity.Success })
                    } else {
                        floatLayer.createInfoBar({ title: qsTr("提示"), text: qsTr("后端暂不可用"), severity: Severity.Warning })
                    }
                }
            }
            Button {
                text: qsTr("重新获取歌词")
                onClicked: {
                    if (backend && typeof backend.force_lyrics_refresh === "function") {
                        backend.force_lyrics_refresh()
                        floatLayer.createInfoBar({ title: qsTr("已触发"), text: qsTr("正在重新获取歌词"), severity: Severity.Success })
                    } else {
                        floatLayer.createInfoBar({ title: qsTr("提示"), text: qsTr("后端暂不可用"), severity: Severity.Warning })
                    }
                }
            }
            Button {
                text: qsTr("清空歌词缓存")
                onClicked: {
                    if (backend && typeof backend.clear_cache === "function") {
                        backend.clear_cache()
                        floatLayer.createInfoBar({ title: qsTr("已清空"), text: qsTr("歌词缓存已清空"), severity: Severity.Success })
                    } else {
                        floatLayer.createInfoBar({ title: qsTr("提示"), text: qsTr("后端暂不可用"), severity: Severity.Warning })
                    }
                }
            }
            Button {
                text: qsTr("重置为默认")
                onClicked: {
                    apiUrlField.text = "https://voicehub.lao-shui.top/api/songs/public"
                    saveSetting("api_url", apiUrlField.text)
                    startTimeField.text = "12:20:00"
                    saveSetting("broadcast_start_time", startTimeField.text)
                    widthField.text = "400"
                    saveSetting("widget_width", 400)
                    cookieField.text = ""
                    saveSetting("netease_cookie", cookieField.text)
                    debugDateBox.checked = false
                    saveSetting("use_debug_schedule_date", false)
                    debugDateField.text = "1970-01-01"
                    saveSetting("debug_schedule_date", debugDateField.text)
                    debugTimeField.text = ""
                    saveSetting("debug_playback_time", debugTimeField.text)
                    enableLyricsBox.checked = true
                    saveSetting("enable_lyrics", true)
                    floatLayer.createInfoBar({ title: qsTr("重置成功"), text: qsTr("已恢复默认配置"), severity: Severity.Success })
                }
            }
        }

        InfoBar {
            Layout.fillWidth: true
            Layout.topMargin: 12
            title: qsTr("提示")
            severity: Severity.Info
            closable: false
            text: qsTr("建议先测试连接，再手动刷新。") + "<br>" +
                  qsTr("调试日期格式必须为 yyyy-MM-dd，例如 2026-08-19。")
        }
    }

    function testApiConnection() {
        var url = apiUrlField.text
        if (!url) {
            floatLayer.createInfoBar({ title: qsTr("提示"), text: qsTr("API 地址为空"), severity: Severity.Warning })
            return
        }
        floatLayer.createInfoBar({ title: qsTr("正在测试"), text: qsTr("正在尝试连接到 API..."), severity: Severity.Info, duration: 1000 })
        var xhr = new XMLHttpRequest()
        xhr.onreadystatechange = function() {
            if (xhr.readyState !== XMLHttpRequest.DONE) return
            if (xhr.status === 200) {
                try {
                    var json = JSON.parse(xhr.responseText)
                    var valid = Array.isArray(json) || (json && json.data && Array.isArray(json.data.schedules))
                    floatLayer.createInfoBar({
                        title: valid ? qsTr("连接成功") : qsTr("格式异常"),
                        text: valid ? qsTr("API 响应正常") : qsTr("连接成功，但返回格式不兼容"),
                        severity: valid ? Severity.Success : Severity.Warning
                    })
                } catch (e) {
                    floatLayer.createInfoBar({ title: qsTr("解析失败"), text: qsTr("返回内容不是合法 JSON"), severity: Severity.Warning })
                }
            } else {
                floatLayer.createInfoBar({ title: qsTr("连接失败"), text: qsTr("无法连接到服务器: ") + xhr.status + " " + xhr.statusText, severity: Severity.Error })
            }
        }
        xhr.open("GET", url)
        xhr.send()
    }
}


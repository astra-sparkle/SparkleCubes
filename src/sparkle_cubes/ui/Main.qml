import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami

Kirigami.ApplicationWindow {
    id: root

    title: "SparkleCubes"
    width: 900
    height: 600

    pageStack.initialPage: Kirigami.Page {
        title: "概览"

        ColumnLayout {
            anchors.centerIn: parent
            spacing: Kirigami.Units.largeSpacing

            Kirigami.Heading {
                Layout.alignment: Qt.AlignHCenter
                level: 2
                text: "软件包与桌面组件更新"
            }

            Kirigami.PlaceholderMessage {
                Layout.alignment: Qt.AlignHCenter
                text: "更新源及可用更新将在此显示。"
            }
        }
    }
}

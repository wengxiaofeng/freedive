import Foundation

/// Only fixed UI vocabulary may leave the Mac. A shortcut can be assigned
/// to a recent file, a bookmark or an item containing selected text. The
/// full local scan can still verify a requested title outside this list.
enum ShortcutCatalog {
    private static let publicLabels: Set<String> = {
        let labels = """
        New|New File|New Document|New Folder|New Window|New Tab|Open|Open File|Open Location|Open Folder
        New Item|New List|New Group|New Project|New Note|New Task|New Event|New Reminder|New Shortcut|New Message|New Contact
        New Sheet|New Page|New Slide|New Table
        Play|Pause|Play All|Previous|Next|Go to Beginning|Go to End|Step Forward|Step Backward
        Close|Close Window|Close Tab|Close All|Save|Save As|Save All|Duplicate|Rename|Move To|Revert|Export|Print|Page Setup
        Undo|Redo|Cut|Copy|Paste|Paste and Match Style|Select All|Delete|Find|Find Next|Find Previous|Replace|Find and Replace
        Make Plain Text|Make Rich Text|Bold|Italic|Underline|Show Fonts|Show Colors|Spelling and Grammar
        Zoom In|Zoom Out|Actual Size|Enter Full Screen|Exit Full Screen|Show Sidebar|Hide Sidebar|Settings|Preferences
        Back|Forward|Go Back|Go Forward|Reload|Reload Page|Refresh|Stop|Search|Reopen Closed Tab|Show All Tabs
        Show Next Tab|Show Previous Tab|Select Next Tab|Select Previous Tab|Next Tab|Previous Tab
        Go to Folder|Go to the Folder|Enclosing Folder|Get Info|Move to Trash|Show View Options|As List|As Icons
        Desktop|Documents|Downloads|Applications|Home|Shared|Network|Utilities|Computer|AirDrop|iCloud Drive
        新建|新建文件|新建文稿|新建文件夹|新建窗口|新建标签页|新建标签|打开|打开文件|打开位置|打开文件夹
        新建项目|新建列表|新建群组|新建工程|新建备忘录|新建任务|新建日程|新建提醒事项|新建快捷指令|新建信息|新建邮件|新建联系人
        新建工作表|新建页面|新建幻灯片|新建表格
        播放|暂停|全部播放|上一个|下一个|移到开头|移到结尾|向前一步|向后一步
        关闭|关闭窗口|关闭标签页|关闭标签|全部关闭|保存|储存|存储|另存为|存储为|全部保存|全部存储|复制|制作副本|重命名|移到|复原|导出|打印|页面设置
        撤销|撤回|重做|剪切|拷贝|粘贴|粘贴并匹配样式|全选|删除|查找|查找下一个|查找上一个|替换|查找和替换
        制作纯文本|制作多信息文本|转换为纯文本|制作富文本|粗体|斜体|下划线|显示字体|显示颜色|拼写和语法
        放大|缩小|实际大小|进入全屏幕|退出全屏幕|进入全屏|退出全屏|显示边栏|隐藏边栏|设置|偏好设置
        后退|返回|前进|重新载入|重新载入页面|重新加载|重新加载页面|刷新|停止|搜索|重新打开关闭的标签页|显示所有标签页
        显示下一个标签页|显示上一个标签页|选择下一个标签页|选择上一个标签页|下一个标签页|上一个标签页
        前往文件夹|上层文件夹|显示简介|移到废纸篓|显示查看选项|为列表|为图标|桌面|文稿|下载|应用程序|个人|共享|网络|实用工具|电脑|隔空投送
        """
        return Set(labels.split { $0 == "|" || $0.isNewline }.map(String.init))
    }()

    static func shareable(_ local: [String: String]) -> [String: String] {
        let entries = local.filter { publicLabels.contains($0.value) }.sorted { $0.key < $1.key }
        return Dictionary(uniqueKeysWithValues: entries.prefix(128).map { ($0.key, $0.value) })
    }
}

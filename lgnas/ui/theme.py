"""Clean Windows 11-inspired stylesheet for LG NAS Drive (NC5)."""

APP_STYLESHEET = """
QMainWindow, QDialog {
    background-color: #F4F6FA;
    color: #0F172A;
    font-family: "Malgun Gothic", "Segoe UI", sans-serif;
    font-size: 13px;
}

QWidget {
    font-family: "Malgun Gothic", "Segoe UI", sans-serif;
    color: #0F172A;
}

/* Header Banner */
QFrame#HeaderBanner {
    background-color: #FFFFFF;
    border-bottom: 1px solid #E2E8F0;
}

QLabel#AppTitle {
    font-size: 18px;
    font-weight: 700;
    color: #0F172A;
}

QLabel#AppSubtitle {
    font-size: 12px;
    color: #64748B;
}

QLabel#RoutePill {
    padding: 5px 12px;
    border-radius: 13px;
    font-size: 12px;
    font-weight: 600;
}

/* Tab Widget */
QTabWidget::pane {
    border: none;
    background-color: #F4F6FA;
}

QTabBar::tab {
    background-color: transparent;
    color: #64748B;
    padding: 10px 18px;
    margin-right: 4px;
    font-size: 13px;
    font-weight: 600;
    border-bottom: 2px solid transparent;
}

QTabBar::tab:selected {
    color: #A50034;
    border-bottom: 2px solid #A50034;
}

QTabBar::tab:hover:!selected {
    color: #0F172A;
    background-color: #E2E8F0;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
}

/* Cards */
QFrame#Card, QFrame#DriveCard {
    background-color: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-radius: 12px;
}

QFrame#DriveCard:hover {
    border: 1px solid #CBD5E1;
}

QFrame#WarnBanner {
    background-color: #FEF3C7;
    border: 1px solid #F59E0B;
    border-radius: 10px;
}

QLabel#SectionTitle {
    font-size: 14px;
    font-weight: 700;
    color: #0F172A;
}

QLabel#MutedText {
    font-size: 12px;
    color: #64748B;
}

/* Buttons */
QPushButton {
    background-color: #FFFFFF;
    color: #1E293B;
    border: 1px solid #CBD5E1;
    border-radius: 8px;
    padding: 7px 14px;
    font-size: 13px;
    font-weight: 600;
}

QPushButton:hover {
    background-color: #F8FAFC;
    border-color: #94A3B8;
}

QPushButton:pressed {
    background-color: #E2E8F0;
}

QPushButton:disabled {
    background-color: #F1F5F9;
    color: #94A3B8;
    border-color: #E2E8F0;
}

QPushButton#PrimaryBtn {
    background-color: #A50034;
    color: #FFFFFF;
    border: 1px solid #8E002C;
}

QPushButton#PrimaryBtn:hover {
    background-color: #8E002C;
}

QPushButton#PrimaryBtn:pressed {
    background-color: #750024;
}

QPushButton#SuccessBtn {
    background-color: #059669;
    color: #FFFFFF;
    border: 1px solid #047857;
}

QPushButton#SuccessBtn:hover {
    background-color: #047857;
}

QPushButton#DangerBtn {
    background-color: #FFFFFF;
    color: #DC2626;
    border: 1px solid #FECACA;
}

QPushButton#DangerBtn:hover {
    background-color: #FEF2F2;
    border-color: #F87171;
}

/* Inputs */
QLineEdit, QComboBox, QSpinBox {
    background-color: #FFFFFF;
    color: #0F172A;
    border: 1px solid #CBD5E1;
    border-radius: 8px;
    padding: 7px 10px;
    font-size: 13px;
    selection-background-color: #A50034;
}

QLineEdit:focus, QComboBox:focus, QSpinBox:focus {
    border: 1.5px solid #A50034;
}

QComboBox::drop-down {
    border: none;
    width: 24px;
}

QCheckBox {
    spacing: 8px;
    font-size: 13px;
}

/* Table / Lists */
QTableWidget {
    background-color: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-radius: 10px;
    gridline-color: #F1F5F9;
    selection-background-color: #FCE7F3;
    selection-color: #0F172A;
}

QHeaderView::section {
    background-color: #F8FAFC;
    color: #475569;
    font-weight: 700;
    padding: 8px;
    border: none;
    border-bottom: 1px solid #E2E8F0;
}

QListWidget {
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 8px;
    padding: 4px;
}

QListWidget::item {
    padding: 6px 8px;
    border-radius: 6px;
}

QListWidget::item:selected {
    background-color: #FCE7F3;
    color: #8E002C;
    font-weight: 600;
}

QPlainTextEdit#LogView {
    background-color: #0F172A;
    color: #E2E8F0;
    border: 1px solid #1E293B;
    border-radius: 10px;
    font-family: "Consolas", "D2Coding", monospace;
    font-size: 12px;
    padding: 10px;
}

QScrollArea {
    border: none;
    background-color: transparent;
}
"""

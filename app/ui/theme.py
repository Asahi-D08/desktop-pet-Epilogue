from __future__ import annotations

from app.config.character import ThemeColors


FONT_STACK = '"PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif'


def build_stylesheet(theme: ThemeColors) -> str:
    t = theme
    return f"""
    QWidget {{
        font-family: {FONT_STACK};
        font-size: 14px;
        color: {t.text_color};
    }}
    QDialog, QWidget#ChatPanel {{
        background: {t.page_background_color};
    }}
    QWidget#ChatPanel {{
        border: 1px solid {t.border_color};
        border-radius: 14px;
    }}
    QWidget#QuickInputBar {{
        background: {t.page_background_color};
        border: 1px solid {t.border_color};
        border-radius: 12px;
    }}
    QWidget#QuickInputBar QPlainTextEdit {{
        background: {t.input_background_color};
        border: 1px solid {t.border_color};
        border-radius: 8px;
        font-size: 13px;
    }}
    QWidget#QuickInputBar QPushButton {{
        padding: 4px 10px;
        font-size: 13px;
    }}
    QWidget#QuickInputBar QPushButton#Music {{
        background: {t.panel_background_color};
        color: {t.secondary_text_color};
        border: 1px solid {t.border_color};
        padding: 0;
        font-size: 18px;
    }}
    QWidget#QuickInputBar QPushButton#Music:hover {{ background: {t.bubble_background_color}; }}
    QWidget#QuickInputBar QPushButton#Music[active="true"] {{
        background: {t.primary_color};
        color: white;
        border-color: {t.primary_color};
    }}
    QListWidget {{
        background: {t.input_background_color};
        border: 1px solid {t.border_color};
        border-radius: 8px;
        padding: 4px;
        outline: none;
    }}
    QListWidget::item {{ padding: 5px 8px; border-radius: 6px; }}
    QListWidget::item:hover {{ background: {t.panel_background_color}; }}
    QListWidget::item:selected {{ background: {t.primary_color}; color: white; }}
    QSlider::groove:horizontal {{ height: 4px; background: {t.border_color}; border-radius: 2px; }}
    QSlider::sub-page:horizontal {{ background: {t.primary_color}; border-radius: 2px; }}
    QSlider::handle:horizontal {{
        background: {t.primary_color};
        width: 14px; height: 14px; margin: -5px 0; border-radius: 7px;
    }}
    QLabel#PanelTitle {{
        font-size: 15px;
        font-weight: 600;
        color: {t.primary_color};
    }}
    QLabel#Hint, QLabel#Status {{
        color: {t.muted_text_color};
        font-size: 12px;
    }}
    QLabel#SectionTitle {{
        font-weight: 600;
        color: {t.secondary_text_color};
        margin-top: 8px;
    }}
    QLineEdit, QComboBox, QSpinBox {{
        background: {t.input_background_color};
        border: 1px solid {t.border_color};
        border-radius: 8px;
        padding: 6px 8px;
        selection-background-color: {t.primary_color};
    }}
    QPlainTextEdit {{
        background: {t.input_background_color};
        border: 1px solid {t.border_color};
        border-radius: 8px;
        selection-background-color: {t.primary_color};
    }}
    QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QSpinBox:focus {{
        border: 1px solid {t.primary_color};
    }}
    QPushButton {{
        background: {t.primary_color};
        color: white;
        border: none;
        border-radius: 8px;
        padding: 7px 14px;
        font-weight: 600;
    }}
    QPushButton:hover {{ background: {t.primary_hover_color}; }}
    QPushButton:disabled {{ background: {t.border_color}; color: white; }}
    QPushButton#Secondary {{
        background: {t.panel_background_color};
        color: {t.secondary_text_color};
        border: 1px solid {t.border_color};
    }}
    QPushButton#Secondary:hover {{ background: {t.bubble_background_color}; }}
    QPushButton#Icon {{
        background: transparent;
        color: {t.secondary_text_color};
        border: 1px solid transparent;
        border-radius: 8px;
        padding: 4px 8px;
        font-weight: 500;
    }}
    QPushButton#Icon:hover {{ background: {t.panel_background_color}; border-color: {t.border_color}; }}
    QPushButton#Icon:checked {{
        background: {t.primary_color};
        color: white;
    }}
    QCheckBox {{ spacing: 8px; }}
    QCheckBox::indicator {{
        width: 16px; height: 16px;
        border: 1px solid {t.border_color};
        border-radius: 4px;
        background: {t.input_background_color};
    }}
    QCheckBox::indicator:checked {{
        background: {t.primary_color};
        border-color: {t.primary_color};
    }}
    QScrollArea {{ border: none; background: transparent; }}
    QScrollBar:vertical {{
        background: transparent; width: 8px; margin: 2px;
    }}
    QScrollBar::handle:vertical {{
        background: {t.border_color}; border-radius: 4px; min-height: 24px;
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QTabWidget::pane {{ border: 1px solid {t.border_color}; border-radius: 8px; top: -1px; }}
    QTabBar::tab {{
        background: {t.panel_background_color};
        color: {t.secondary_text_color};
        padding: 6px 14px;
        border: 1px solid {t.border_color};
        border-bottom: none;
        border-top-left-radius: 8px; border-top-right-radius: 8px;
        margin-right: 2px;
    }}
    QTabBar::tab:selected {{ background: {t.page_background_color}; color: {t.primary_color}; }}
    QMenu {{
        background: {t.page_background_color};
        border: 1px solid {t.border_color};
        border-radius: 8px;
        padding: 6px;
    }}
    QMenu::item {{ padding: 6px 18px; border-radius: 6px; }}
    QMenu::item:selected {{ background: {t.panel_background_color}; color: {t.primary_color}; }}
    QMenu::separator {{ height: 1px; background: {t.border_color}; margin: 4px 8px; }}
    QToolTip {{
        background: {t.page_background_color};
        color: {t.text_color};
        border: 1px solid {t.border_color};
        padding: 4px 6px;
    }}
    """


def bubble_style(theme: ThemeColors) -> str:
    return (
        f"background: {theme.bubble_background_color}; color: {theme.text_color};"
        f" border: 1px solid {theme.border_color}; border-radius: 14px; padding: 10px 14px;"
        " font-size: 15px; line-height: 1.4;"
    )


def user_message_style(theme: ThemeColors) -> str:
    return (
        f"background: {theme.primary_color}; color: white; border-radius: 12px;"
        " padding: 8px 12px; font-size: 14px;"
    )


def assistant_message_style(theme: ThemeColors) -> str:
    return (
        f"background: {theme.panel_background_color}; color: {theme.text_color};"
        f" border: 1px solid {theme.border_color}; border-radius: 12px; padding: 8px 12px; font-size: 14px;"
    )


def system_message_style(theme: ThemeColors) -> str:
    return f"color: {theme.muted_text_color}; font-size: 12px; padding: 2px 6px;"

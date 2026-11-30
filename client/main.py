"""Flet entry point for the Caresaar Android app."""

import flet as ft

from caresaar.feature.home.android_view import show_home
from caresaar.feature.reminders.android_view import show_reminder_demo
from caresaar.feature.reminders.demo import demo_enabled

if __name__ == "__main__":
    ft.run(show_reminder_demo if demo_enabled() else show_home)

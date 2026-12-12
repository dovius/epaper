"""
Notifications Scene - Display pending notifications
"""

from datetime import datetime, timedelta
from typing import Optional
from PIL import Image, ImageDraw

from layout import clean_text, fit_line
from .base import Scene, SceneConfig


class NotificationsScene(Scene):
    """Display notifications"""
    
    id = "notifications"
    name = "Notifications"
    description = "Display pending notifications"
    icon = "🔔"
    
    settings_schema = [
        {
            'key': 'max_notifications',
            'label': 'Max Notifications',
            'type': 'number',
            'default': 5,
            'min': 1,
            'max': 10,
        }
    ]
    
    # Class-level notification storage, kept in notifications.json so it
    # survives restarts. Ids keep counting up, also after a clear.
    STATE_FILE = "notifications.json"
    _notifications: list[dict] = []
    _next_id: int = 0
    _listeners: set = set()
    _revision: int = 0
    
    @classmethod
    def load(cls):
        """Load saved notifications (called once by SceneManager)"""
        state = cls.load_state(cls.STATE_FILE, {})
        cls._notifications = state.get('notifications', [])
        cls._next_id = state.get('next_id', max((n['id'] for n in cls._notifications), default=-1) + 1)
        cls._prune()
    
    @classmethod
    def _save(cls):
        cls.save_state(cls.STATE_FILE, {'next_id': cls._next_id, 'notifications': cls._notifications})
        cls._revision += 1
        for changed in tuple(cls._listeners):
            changed()
    
    @classmethod
    def _prune(cls):
        """Drop expired notifications"""
        now = datetime.now().isoformat()
        active = [n for n in cls._notifications if not n.get('expires_at') or n['expires_at'] > now]
        if len(active) != len(cls._notifications):
            cls._notifications = active
            cls._save()
    
    @classmethod
    def add_notification(cls, title: str, message: str, priority: str = "normal",
                         expires_in_minutes: Optional[int] = None) -> dict:
        """Add a notification. With expires_in_minutes it disappears after that,
        read or not."""
        now = datetime.now()
        notification = {
            'id': cls._next_id,
            'title': title,
            'message': message,
            'priority': priority,  # low, normal, high
            'timestamp': now.isoformat(),
            'expires_at': (now + timedelta(minutes=expires_in_minutes)).isoformat() if expires_in_minutes else None,
            'read': False,
        }
        cls._next_id += 1
        cls._notifications.append(notification)
        cls._save()
        return notification
    
    @classmethod
    def get_notifications(cls) -> list[dict]:
        """All notifications that haven't expired, read ones included"""
        cls._prune()
        return cls._notifications
    
    @classmethod
    def clear_notifications(cls):
        """Clear all notifications"""
        cls._notifications = []
        cls._save()
    
    @classmethod
    def mark_read(cls, notification_id: int) -> bool:
        """Mark notification as read. False if there is no such notification."""
        for n in cls._notifications:
            if n['id'] == notification_id:
                n['read'] = True
                cls._save()
                return True
        return False
    
    @classmethod
    def get_unread_count(cls) -> int:
        """Get count of unread notifications"""
        return sum(1 for n in cls.get_notifications() if not n.get('read', False))
    
    @classmethod
    def has_notifications(cls) -> bool:
        """Check if there are any unread notifications"""
        return cls.get_unread_count() > 0
    
    async def fetch_data(self) -> dict:
        """Rank display candidates without changing the persisted API history."""
        max_count = self.config.settings.get('max_notifications', 5)
        unread = [dict(n) for n in self.get_notifications() if not n.get('read', False)]
        ranks = {'high': 2, 'normal': 1, 'low': 0}
        unread.sort(key=lambda n: (ranks.get(n.get('priority'), 1),
                                   n.get('timestamp', ''), n['id']), reverse=True)
        return {'notifications': unread[:max_count], 'total_unread': len(unread)}

    async def render_cached(self, generator) -> Image.Image:
        # Notification state is local and cheap; never reuse read/expired data.
        return await self.generate(generator)

    def render(self, data: dict, generator) -> Image.Image:
        """Two complete rows, with pixel-fitted text and an overflow count."""
        img = generator.create_blank()
        notifications = data.get('notifications', [])
        total = data.get('total_unread', 0)
        generator.draw_header(img, f"Notifications ({total})" if total else "Notifications")
        draw = ImageDraw.Draw(img)

        def line(text, font, x, y, width):
            text = " ".join(clean_text(text, font)[0].split())
            text = fit_line(text, font, width)
            while text and font.getbbox(text)[2] - font.getbbox(text)[0] > width:
                text = fit_line(text[:-1], font, width - 1)
            left, top, _, _ = font.getbbox(text)
            draw.text((x - left, y - top), text, font=font, fill=0)

        if not notifications:
            line("No new notifications", generator.get_font(18), 8, 50, generator.width - 16)
            img.info['notification_ids'] = ()
            return img

        font_title = generator.get_font(16, "bold")
        font_msg = generator.get_font(14, "medium")
        font_time = generator.get_font(12, "mono")
        shown = notifications[:2]
        for index, notif in enumerate(shown):
            y = 27 + index * 36
            time_str = ""
            if notif.get('timestamp'):
                try:
                    time_str = datetime.fromisoformat(notif['timestamp']).strftime("%H:%M")
                except (TypeError, ValueError):
                    pass
            time_width = max(font_time.getbbox(time_str)[2], int(font_time.getlength(time_str)) + 1)
            time_x = generator.width - 8 - time_width
            if notif.get('priority') == 'high':
                draw.rectangle([4, y, 6, y + 13], fill=0)
            line(notif.get('title', 'Notification'), font_title, 10, y, time_x - 16)
            line(time_str, font_time, time_x, y + 2, time_width)
            line(notif.get('message', ''), font_msg, 10, y + 18, generator.width - 20)
            if index + 1 < len(shown):
                draw.line([(8, y + 34), (generator.width - 8, y + 34)], fill=0)
        if total > len(shown):
            line(f"+{total - len(shown)} more", generator.get_font(10), 10, 106, generator.width - 20)
        img.info['notification_ids'] = tuple(n['id'] for n in shown)
        return img


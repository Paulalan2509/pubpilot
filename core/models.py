from django.db import models


class Pub(models.Model):
    """
    Represents a pub or drinking establishment
    managed by PubPilot.
    """

    name = models.CharField(max_length=200)

    address = models.TextField(
        blank=True
    )

    phone_number = models.CharField(
        max_length=20,
        blank=True
    )

    currency = models.CharField(
        max_length=3,
        default='XAF'
    )

    timezone = models.CharField(
        max_length=50,
        default='Africa/Douala'
    )

    language = models.CharField(
        max_length=10,
        default='fr'
    )

    is_active = models.BooleanField(
        default=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    class Meta:
        verbose_name = 'Pub'
        verbose_name_plural = 'Pubs'
        ordering = ['name']

    def __str__(self):
        return self.name


class PubSetting(models.Model):
    """
    Stores operational settings for an individual pub.
    """

    pub = models.OneToOneField(
        Pub,
        on_delete=models.CASCADE,
        related_name='settings'
    )

    default_credit_days = models.PositiveSmallIntegerField(
        default=7
    )

    low_stock_alert_enabled = models.BooleanField(
        default=True
    )

    allow_negative_stock = models.BooleanField(
        default=False
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    class Meta:
        verbose_name = 'Pub Setting'
        verbose_name_plural = 'Pub Settings'

    def __str__(self):
        return f'Settings for {self.pub.name}'
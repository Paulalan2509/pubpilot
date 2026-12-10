from django.db import models
from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.db.models import Q


class User(AbstractUser):
    """
    Custom user model for PubPilot.

    Stores authentication and personal information.
    Business-specific roles are stored in PubMembership.
    """

    phone_number = models.CharField(
        max_length=20,
        blank=True,
        null=True
    )

    def __str__(self):
        return self.get_full_name() or self.username


class PubMembership(models.Model):
    """
    Connects a user to a pub and defines their role.
    """

    class Role(models.TextChoices):
        OWNER = 'OWNER', 'Administrateur'
        MANAGER = 'MANAGER', 'Gérant'
        EMPLOYEE = 'EMPLOYEE', 'Serveur(se)'
        CASHIER = 'CASHIER', 'Caissier(ère)'

    pub = models.ForeignKey(
        'core.Pub',
        on_delete=models.PROTECT,
        related_name='memberships'
    )

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='pub_memberships'
    )

    role = models.CharField(
        max_length=20,
        choices=Role.choices
    )

    is_active = models.BooleanField(
        default=True
    )

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_pub_memberships'
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    class Meta:
        verbose_name = 'Pub Membership'
        verbose_name_plural = 'Pub Memberships'

        constraints = [
            models.UniqueConstraint(
                fields=['pub', 'user'],
                name='unique_user_per_pub'
            ),

            models.UniqueConstraint(
                fields=['pub'],
                condition=Q(role='OWNER', is_active=True),
                name='unique_active_owner_per_pub',
            ),
        ]

        ordering = ['pub', 'role', 'user']

    def __str__(self):
        return f'{self.user} - {self.pub} ({self.get_role_display()})'
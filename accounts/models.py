from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.core.validators import MaxLengthValidator
from django.db import models
from django.db.models.functions import Lower


class User(AbstractUser):
    ROLE_LISTENER = "listener"
    ROLE_CURATOR = "curator"
    ROLE_CHOICES = (
        (ROLE_LISTENER, "Listener"),
        (ROLE_CURATOR, "Curator / Admin"),
    )
    VALID_ROLES = (ROLE_LISTENER, ROLE_CURATOR)

    email = models.EmailField(
        "email address",
        unique=True,
        error_messages={
            "unique": "An account with this email address already exists.",
        },
    )
    role = models.CharField(
        max_length=20,
        choices=ROLE_CHOICES,
        default=ROLE_LISTENER,
        help_text="Designates the user role for dashboard routing and access control.",
    )
    contact_number = models.CharField(max_length=20, blank=True, default="")
    bio = models.TextField(
        max_length=300,
        blank=True,
        default="",
        validators=[MaxLengthValidator(300)],
    )

    class Meta(AbstractUser.Meta):
        constraints = [
            models.UniqueConstraint(
                Lower("email"),
                name="accounts_user_unique_lower_email",
            ),
            models.CheckConstraint(
                condition=models.Q(role__in=["listener", "curator"]),
                name="accounts_user_valid_role",
            ),
        ]

    def clean(self):
        super().clean()
        if self.email:
            self.email = self.email.strip().lower()
        if self.role not in self.VALID_ROLES:
            raise ValidationError(
                {"role": "Role must be either 'listener' or 'curator'."}
            )

    def is_curator(self):
        return self.role == self.ROLE_CURATOR or self.is_superuser

    def is_listener(self):
        return self.role == self.ROLE_LISTENER

    def __str__(self):
        return f"{self.username} ({self.get_role_display()})"
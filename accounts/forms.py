from django import forms
from django.contrib.auth.forms import UserCreationForm
from django.core.exceptions import ValidationError
from .models import User


class UserRegistrationForm(UserCreationForm):
    email = forms.EmailField(
        required=True,
        widget=forms.EmailInput(attrs={"class": "form-control", "placeholder": "name@example.com"}),
        help_text="Required. Must be a valid and unique email address.",
    )
    role = forms.ChoiceField(
        choices=User.ROLE_CHOICES,
        initial=User.ROLE_LISTENER,
        widget=forms.Select(attrs={"class": "form-select"}),
        help_text="Select 'Listener' for personal listening or 'Curator' for catalog management.",
    )
    contact_number = forms.CharField(
        required=False,
        max_length=20,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "+63 900 000 0000"}),
    )

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("username", "email", "role", "contact_number")
        widgets = {
            "username": forms.TextInput(attrs={"class": "form-control", "placeholder": "Choose a username"}),
        }

    def clean_username(self):
        username = (self.cleaned_data.get("username") or "").strip()
        if not username:
            raise ValidationError("Username cannot be blank or whitespace only.")
        return username

    def clean_email(self):
        email = (self.cleaned_data.get("email") or "").strip().lower()
        if not email:
            raise ValidationError("A valid email address is required.")
        if User.objects.filter(email__iexact=email).exists():
            raise ValidationError("An account with this email address already exists.")
        return email

    def clean_role(self):
        role = (self.cleaned_data.get("role") or "").strip()
        if role not in User.VALID_ROLES:
            raise ValidationError("Please select a valid role ('Listener' or 'Curator').")
        return role

    def clean_contact_number(self):
        return (self.cleaned_data.get("contact_number") or "").strip()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Style password fields with Bootstrap
        for field in ("password1", "password2", "password", "password_confirm"):
            if field in self.fields:
                self.fields[field].widget.attrs.update({"class": "form-control"})


class UserProfileForm(forms.ModelForm):
    email = forms.EmailField(
        required=True,
        widget=forms.EmailInput(attrs={"class": "form-control"}),
    )

    class Meta:
        model = User
        fields = ("first_name", "last_name", "email", "contact_number", "bio")
        widgets = {
            "first_name": forms.TextInput(attrs={"class": "form-control"}),
            "last_name": forms.TextInput(attrs={"class": "form-control"}),
            "email": forms.EmailInput(attrs={"class": "form-control"}),
            "contact_number": forms.TextInput(attrs={"class": "form-control"}),
            "bio": forms.Textarea(attrs={"class": "form-control", "rows": 3, "maxlength": 300}),
        }

    def clean_first_name(self):
        return (self.cleaned_data.get("first_name") or "").strip()

    def clean_last_name(self):
        return (self.cleaned_data.get("last_name") or "").strip()

    def clean_contact_number(self):
        return (self.cleaned_data.get("contact_number") or "").strip()

    def clean_bio(self):
        bio = (self.cleaned_data.get("bio") or "").strip()
        if len(bio) > 300:
            raise ValidationError("Bio cannot exceed 300 characters.")
        return bio

    def clean_email(self):
        email = (self.cleaned_data.get("email") or "").strip().lower()
        if not email:
            raise ValidationError("A valid email address is required.")
        # Ensure email is unique across other users
        if User.objects.filter(email__iexact=email).exclude(pk=self.instance.pk).exists():
            raise ValidationError("This email is already in use by another account.")
        return email
from django import forms
from django.core.exceptions import ValidationError
from .models import MoodTag, SongFeeling, Track
from .validators import validate_public_http_url


class TrackForm(forms.ModelForm):
    title = forms.CharField(
        max_length=200,
        required=True,
        strip=False,
        error_messages={"required": "Track title is required."},
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "e.g., Clair de Lune",
            }
        ),
    )
    artist = forms.CharField(
        max_length=200,
        required=True,
        strip=False,
        error_messages={"required": "Artist name is required."},
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "e.g., Claude Debussy",
            }
        ),
    )
    moods = forms.ModelMultipleChoiceField(
        queryset=MoodTag.objects.all(),
        required=False,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
        help_text="Select one or more mood tags that match this track.",
    )

    class Meta:
        model = Track
        fields = ("title", "artist", "album", "genre", "preview_url", "moods")
        widgets = {
            "album": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "e.g., Suite bergamasque (Optional)",
                }
            ),
            "genre": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "e.g., Ambient / Classical / Lo-Fi",
                }
            ),
            "preview_url": forms.URLInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "https://open.spotify.com/track/... (Optional)",
                }
            ),
        }
        error_messages = {
            "preview_url": {
                "invalid": "Please enter a valid URL starting with http:// or https://.",
            },
        }

    def clean_title(self):
        title = (self.cleaned_data.get("title") or "").strip()
        if not title:
            raise ValidationError("Track title cannot be blank or whitespace only.")
        return title

    def clean_artist(self):
        artist = (self.cleaned_data.get("artist") or "").strip()
        if not artist:
            raise ValidationError("Artist name cannot be blank or whitespace only.")
        return artist

    def clean_album(self):
        return (self.cleaned_data.get("album") or "").strip()

    def clean_genre(self):
        return (self.cleaned_data.get("genre") or "").strip()

    def clean_preview_url(self):
        url = (self.cleaned_data.get("preview_url") or "").strip()
        if url:
            try:
                return validate_public_http_url(url, field_label="preview URL")
            except ValidationError:
                raise ValidationError(
                    "Please enter a valid public preview URL starting with http:// or https://."
                )
        return url

    def clean(self):
        cleaned_data = super().clean()
        for field_name in ("title", "artist", "album", "genre", "preview_url"):
            value = cleaned_data.get(field_name)
            if isinstance(value, str):
                cleaned_data[field_name] = value.strip()

        title = cleaned_data.get("title", "")
        artist = cleaned_data.get("artist", "")
        preview_url = cleaned_data.get("preview_url", "")

        if "title" not in self.errors and not title:
            self.add_error("title", "Track title cannot be blank or whitespace only.")
        if "artist" not in self.errors and not artist:
            self.add_error("artist", "Artist name cannot be blank or whitespace only.")
        if preview_url and "preview_url" not in self.errors:
            try:
                cleaned_data["preview_url"] = validate_public_http_url(
                    preview_url, field_label="preview URL"
                )
            except ValidationError:
                self.add_error(
                    "preview_url",
                    "Please enter a valid public preview URL starting with http:// or https://.",
                )

        return cleaned_data


class SongFeelingForm(forms.ModelForm):
    MAX_MOOD_TAGS = 3
    MAX_NOTE_LENGTH = 240

    moods = forms.ModelMultipleChoiceField(
        queryset=MoodTag.objects.all(),
        required=False,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
        help_text="Choose 1 to 3 moods that capture how this song feels to you.",
    )

    class Meta:
        model = SongFeeling
        fields = ("moods", "note", "is_favorite")
        widgets = {
            "note": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 3,
                    "maxlength": 240,
                    "placeholder": "Share your personal memory, reflection, or emotional association with this song (up to 240 chars)...",
                }
            ),
            "is_favorite": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }
        error_messages = {
            "note": {
                "max_length": "Personal reflection note cannot exceed 240 characters.",
            },
        }

    def __init__(self, *args, listener=None, track=None, **kwargs):
        self.listener = listener
        self.track = track
        super().__init__(*args, **kwargs)

    def clean_note(self):
        note = (self.cleaned_data.get("note") or "").strip()
        if len(note) > self.MAX_NOTE_LENGTH:
            raise ValidationError(
                f"Personal reflection note cannot exceed {self.MAX_NOTE_LENGTH} characters."
            )
        return note

    def clean(self):
        cleaned_data = super().clean()
        moods = cleaned_data.get("moods")
        note = (cleaned_data.get("note") or "").strip()
        cleaned_data["note"] = note

        if len(note) > self.MAX_NOTE_LENGTH and "note" not in self.errors:
            self.add_error(
                "note",
                f"Personal reflection note cannot exceed {self.MAX_NOTE_LENGTH} characters.",
            )

        if moods and len(moods) > self.MAX_MOOD_TAGS:
            self.add_error(
                "moods",
                f"You can select at most {self.MAX_MOOD_TAGS} mood tags for a personal song meaning.",
            )
            raise ValidationError(
                f"Please select no more than {self.MAX_MOOD_TAGS} mood tags for a single track."
            )

        if (not moods or len(moods) == 0) and not note and "note" not in self.errors:
            raise ValidationError(
                "Please select at least 1 mood tag or write a non-empty personal note."
            )

        # Prevent duplicate (listener, track) creation with a clear validation error instead of IntegrityError
        if (
            not self.instance.pk
            and self.listener is not None
            and self.track is not None
            and SongFeeling.objects.filter(
                listener=self.listener,
                track=self.track,
            ).exists()
        ):
            raise ValidationError(
                "You already have a saved personal meaning for this track. Please edit your existing entry instead."
            )

        return cleaned_data

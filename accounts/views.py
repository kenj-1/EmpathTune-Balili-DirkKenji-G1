from django.contrib import messages
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods
from .forms import UserRegistrationForm


@require_http_methods(["GET", "HEAD", "POST"])
def register_view(request):
    if request.user.is_authenticated:
        return redirect("dashboard:router")

    if request.method == "POST":
        form = UserRegistrationForm(request.POST)
        if form.is_valid():
            try:
                with transaction.atomic():
                    user = form.save()
            except IntegrityError:
                form.add_error(
                    None,
                    "An account with this username or email address already exists.",
                )
                messages.error(request, "Please correct the errors indicated below.")
            else:
                messages.success(
                    request,
                    f"Account successfully created for {user.username}! You can now log in.",
                )
                return redirect("login")
        else:
            messages.error(request, "Please correct the errors indicated below.")
    else:
        form = UserRegistrationForm()

    return render(request, "registration/signup.html", {"form": form})
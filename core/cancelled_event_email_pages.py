from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods

from core import cancelled_event_email as cancellations, waiting_email
from core.cache import personal_response


@csrf_exempt
@personal_response
@sensitive_post_parameters()
@sensitive_variables()
@require_http_methods(["GET", "HEAD", "POST"])
def stop_page(request, value=""):
    state = "ask"
    if request.method == "POST":
        found = waiting_email.CODE.findall(value or request.POST.get("code", "")[:2000])
        state = "stopped" if found and cancellations.stop(found[-1]) else "unknown"
    response = render(request, "core/waiting_email_stop.html",
                      {"state": state, "value": value, "home": reverse("shell"), "cancellations": True})
    response["Referrer-Policy"] = "same-origin"
    response["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    return response

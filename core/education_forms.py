"""Bound controls for Education. No identity, grant or head is taken from a choice label."""

import logging

from django import forms
from django.db import Error
from django.urls import reverse

from src.intevia.services import education_calendar as dates
from src.intevia.services.education_circle_authority import CourseRefused
from src.intevia.services import education_delivery_mode as mode
from core.text_editor_field import TextEditorField
from src.intevia.services.text_display import editor_link_decisions


def words(label, required="", help="", maximum=None, rich=False):
    cls = TextEditorField if rich else forms.CharField
    errors = {"required": required}
    if maximum:
        errors["max_length"] = f"Shorten the {label.lower()} to {maximum} characters or fewer."
    return cls(label=label, help_text=help, required=bool(required), max_length=maximum, error_messages=errors)


def topic_title():
    field = words("Discussion title", "Enter a discussion title.",
                  "Up to 90 characters. The full name stays in About.", 90)
    field.error_messages["max_length"] = "Shorten the discussion title to 90 characters or fewer. The full name stays in About."
    field.widget.attrs.pop("maxlength", None)  # Keep the complete initial Unicode name editable.
    return field


def choice(label, choices, initial=None, required=True):
    return forms.ChoiceField(label=label, choices=choices, initial=initial, required=required)


def reason(label="Reason for saving", message="Give a reason for the change.", maximum=None):
    return words(label, message, maximum=maximum)


def curriculum(start):
    return dict(name=words("Curriculum name", "Enter a curriculum name.", "Choose a name members will recognise.", 90),
                description=words("Description (optional)", help="Explain what the courses have in common.", maximum=240),
                reason=reason("Reason for starting" if start else "Reason for this change"))


def definition(edit, educators):
    return dict(
        title=words("Course name", "Enter a course name.", "Use up to 45 characters.", 45),
        description=words("About this course", "Describe the course.", "Describe what people will do. Use up to 4,096 characters.", 4096, True),
        objectives=words("Learning objectives", "Enter a learning objective.", "What should people be able to do afterwards? Use up to 4,096 characters.", 4096, True),
        audience=words("Who it’s for (optional)", help="Describe who would benefit.", rich=True),
        delivery_mode=choice("How will people learn?", [("", "Decide later"), *mode.LABELS.items()],
                             required=False),
        estimated_duration_days=forms.IntegerField(
            label="Estimated duration in days", required=False, min_value=1, max_value=2147483647,
            help_text="Enter whole days. A self-led Course needs an estimate before release."),
        educator=forms.ChoiceField(label="Educator for an Educator-led Course",
                                   choices=[("", "No educator chosen"), *educators], required=False,
                                   error_messages={"invalid_choice": mode.CHOOSE}),
        reason=words("Reason for this change", "Give a reason for this change.",
                     "What changed and why? Use up to 255 characters." if edit else "Why are you adding this course?",
                     255 if edit else None))


def availability_fields():
    return {
        "opens_on": forms.DateField(label="Enrolment opens (self-led only)", required=False,
                                    input_formats=["%Y-%m-%d"], widget=forms.DateInput(
                                        format="%Y-%m-%d", attrs={"type": "date"}),
                                    help_text="Required for a self-led Course. Dates use UTC."),
        "available_until": forms.DateField(label="Available until (self-led, optional)", required=False,
                                           input_formats=["%Y-%m-%d"], widget=forms.DateInput(
                                               format="%Y-%m-%d", attrs={"type": "date"}),
                                           help_text="New learners can start through this day."),
    }


def session(names, prior, *, writer=None):
    fields = dict(
        title=words("Session title", "Enter a session title.", "Use a short name learners will recognise."),
        objective=words("Learning objective", "Enter a learning objective.", "What will the learner be able to do?", rich=True),
        teaching_text=words("Session text", "Enter the session text.", "Write what the learner will read or do.", rich=True),
        sequence_context=words("Where this fits (optional)", help="What comes before or after this session?", rich=True),
        materials=words("Materials (optional)", help="What will the learner need?", rich=True),
        source_references=words("Sources (optional)", help="Include the documents or other sources you used.", rich=True),
        evidence_expected=words("What to submit", "Say what to submit or enter ‘None’.", "If nothing is needed, enter ‘None’.", rich=True),
        authors=forms.MultipleChoiceField(label="Authors", choices=names, widget=forms.CheckboxSelectMultiple,
            help_text="Include everyone whose work is in this version.", error_messages={"required": "Choose at least one author."}))
    for key, name in prior.items():
        label = ("None of your work remains in this version" if key == writer
                 else f"None of {name}’s work remains in this version")
        fields["drop_" + key] = forms.BooleanField(required=False, label=label)
        fields["why_" + key] = words("What changed?", help="Describe what replaced or removed their contribution.")
    fields["reason"] = words("Reason for saving", "Give a reason for saving this version.", "For a correction, say what you changed and why.")
    return fields


class Task(forms.Form):
    def __init__(self, page, fields, initial):
        super().__init__(page.data, initial=initial, label_suffix="")
        self.fields.update(fields)
        for name, field in fields.items():
            if isinstance(field, TextEditorField):
                field.widget.picker_url = reverse("education_picker", args=[page.org])
                source = self[name].value()
                if isinstance(source, str):
                    field.widget.decisions = editor_link_decisions(source, public=False, credential=page.user)

    def clean(self):
        data = super().clean()
        if "delivery_mode" in self.fields and data.get("educator"):
            if data.get("delivery_mode") == mode.SELF:
                self.add_error("educator", mode.REMOVE)
            elif not data.get("delivery_mode"):
                self.add_error("delivery_mode", mode.MODE)
        for key, field in self.fields.items():
            value = data.get(key)
            if isinstance(value, str) and field.required and not value.strip():
                self.add_error(key, field.error_messages["required"])
            if key.startswith("drop_") and "authors" in data:
                person = key[5:]
                if person not in data["authors"]:
                    if not value:
                        self.add_error(key, "Check the Session authors.")
                    if not data.get("why_" + person):
                        self.add_error("why_" + person, "Give a reason for each contribution that no longer survives.")
                elif value:
                    self.add_error(key, "Check the Session authors.")
        return data


def _calendar_day(label):
    return forms.DateField(label=label, input_formats=["%Y-%m-%d"],
                           widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))


def _offset_label(seconds):
    minutes, rest = divmod(abs(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    sign = "+" if seconds >= 0 else "−"
    return f"UTC{sign}{hours:02}:{minutes:02}" + (f":{rest:02}" if rest else "")


def class_name():
    return words("Class name (optional)", maximum=90,
                 help="A short name to tell classes apart, such as Spring evening class.")


def places():
    return forms.IntegerField(label="Number of places", required=False, min_value=1, max_value=2147483647,
                              help_text="Leave blank for unlimited places.")


class BookedClassForm(forms.Form):
    # What can still change in a class once somebody has enrolled: its name and its number of places.
    def __init__(self, *args, **kwargs):
        super().__init__(*args, label_suffix="", **kwargs)
        self.fields.update(cohort=class_name(), seat_cap=places())


class LedCalendarForm(forms.Form):
    opens_on = _calendar_day("Enrolment opens")
    starts_on = _calendar_day("Course starts")
    ends_on = _calendar_day("Last day of the Course")
    seat_cap = places()

    def __init__(self, *args, sessions, zone, **kwargs):
        super().__init__(*args, **{"label_suffix": ""} | kwargs)
        self.sessions = tuple(sessions)
        self.zone = zone
        self.zone_error = None
        try:
            dates.check_zone(zone, optional=True)
        except CourseRefused as exc:
            self.zone_error = str(exc)
        except Error as exc:
            logging.getLogger(__name__).error("Class time zone check failed. %s", type(exc).__name__)
            self.zone_error = "We could not check the class time zone. Please try again."
        self.fields["opens_on"].help_text = "Dates use UTC."
        for index, (key, title) in enumerate(self.sessions, 1):
            name = f"Class {index} · {title}"
            for side in ("start", "end"):
                prefix = f"class_{key}_{side}"
                self.fields[prefix + "_day"] = _calendar_day(f"{name} · {side} date")
                self.fields[prefix + "_time"] = forms.TimeField(
                    label=f"{name} · {side} time", input_formats=["%H:%M", "%H:%M:%S"],
                    widget=forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
                    help_text="" if self.zone_error else f"Class times use {zone or 'UTC'}. {dates.warning(zone)}".strip(),
                )
                self._keep_seconds(prefix + "_time")
                if not self.zone_error:
                    self._add_occurrence(prefix, name, side)

    def _keep_seconds(self, name):
        # Class times are hours and minutes. A class stored with seconds keeps them until its time is changed:
        # a box that hid them would move the class when its dates are saved.
        field = self.fields[name]
        try:
            at = field.clean(self[name].value())
        except forms.ValidationError:
            return  # The normal field check reports this.
        if at.second:
            field.widget.format = "%H:%M:%S"
            field.widget.attrs["step"] = 1

    def _add_occurrence(self, prefix, name, side):
        # Only the trusted zone and the day/time being displayed determine the choices.
        try:
            day = self.fields[prefix + "_day"].clean(self[prefix + "_day"].value())
            clock = self.fields[prefix + "_time"].clean(self[prefix + "_time"].value())
            choices = dates.occurrences(day, clock, self.zone or dates.BASIS)
        except (forms.ValidationError, CourseRefused):
            return  # The normal field and calendar checks report these errors.
        if len(choices) != 2:
            return
        message = "The clocks go back on this date. Choose the first or second time."
        local = clock.isoformat(timespec="seconds" if clock.second else "minutes")
        self.fields[prefix + "_offset"] = forms.TypedChoiceField(
            label=f"{name} · Which {side} time?",
            choices=[(str(seconds), f"{order} {local} ({_offset_label(seconds)})")
                     for order, (_, seconds) in zip(("First", "Second"), choices, strict=True)],
            coerce=int, widget=forms.RadioSelect, error_messages={"required": message, "invalid_choice": message},
        )

    def full_clean(self):
        super().full_clean()
        if self._errors:
            for field, errors in self._errors.as_data().items():
                for error in errors:
                    logging.getLogger(__name__).warning(
                        "Class calendar refused. %s · %s", field, error.message
                    )

    def clean(self):
        data = super().clean()
        prefix = self.add_prefix("class_")
        expected = {self.add_prefix(field) for field in self.fields}
        if hasattr(self.data, "getlist") and any(len(self.data.getlist(k)) > 1 for k in expected):
            raise forms.ValidationError("A calendar field was sent more than once. Send one value for each field.")
        if self.zone_error:
            raise forms.ValidationError(self.zone_error)
        extra = {key for key in self.data if key.startswith(prefix) and key not in expected}
        if any(key.endswith("_offset") and key.removesuffix("_offset") + "_time" in expected for key in extra):
            raise forms.ValidationError("That time no longer occurs twice. Check the date and time and try again.")
        if extra:
            raise forms.ValidationError("The class list has changed. Check the schedule and try again.")
        if self.errors:
            return data
        rows = tuple(dates.ClassTime(key, data[f"class_{key}_start_day"], data[f"class_{key}_start_time"],
                                    data[f"class_{key}_end_day"], data[f"class_{key}_end_time"],
                                    data.get(f"class_{key}_start_offset"), data.get(f"class_{key}_end_offset"))
                     for key, _ in self.sessions)
        calendar = dates.Calendar(data["opens_on"], data["starts_on"], data["ends_on"], rows, self.zone)
        try:
            dates.window(calendar, tuple(key for key, _ in self.sessions))
        except CourseRefused as exc:
            raise forms.ValidationError(str(exc)) from None
        data["calendar"] = calendar
        return data

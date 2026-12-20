"""Bound controls for Education. No identity, grant or head is taken from a choice label."""

from django import forms
from django.urls import reverse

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
        educator=forms.ChoiceField(label="Educator for an Educator-led Course",
                                   choices=[("", "No educator chosen"), *educators], required=False,
                                   error_messages={"invalid_choice": mode.CHOOSE}),
        reason=words("Reason for this change", "Give a reason for this change.",
                     "What changed and why? Use up to 255 characters." if edit else "Why are you adding this course?",
                     255 if edit else None))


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

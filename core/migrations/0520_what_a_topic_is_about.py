from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0501_a_request_to_hand_a_document_over"),
    ]

    operations = [
        migrations.CreateModel(
            name="TopicSubject",
            fields=[
                ("thread_uuid", models.UUIDField(primary_key=True, serialize=False)),
                ("kind", models.CharField(max_length=24)),
                ("key", models.CharField(max_length=80)),
                ("version", models.PositiveIntegerField(null=True)),
            ],
            options={
                "default_permissions": (),
                "indexes": [models.Index(fields=["kind", "key"], name="topic_subject_thing")],
            },
        ),
        migrations.RunSQL("ALTER TABLE public.core_topicsubject ADD CONSTRAINT topic_subject_thread "
                          "FOREIGN KEY (thread_uuid) REFERENCES public.core_discthread(thread_uuid)"),
    ]

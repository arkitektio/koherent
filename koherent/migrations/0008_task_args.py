from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("koherent", "0007_archive"),
    ]

    operations = [
        migrations.AddField(
            model_name="task",
            name="args",
            field=models.JSONField(
                blank=True,
                help_text="The args the task ran with, as signed (arg claim, checked against ahs). Null when the token did not carry them: an older issuer, or args too large.",
                null=True,
            ),
        ),
    ]

from django.db import migrations, models


class Migration(migrations.Migration):
    """HikerSettings becomes ProviderSettings so more than one Instagram data provider can be configured."""

    dependencies = [
        ('giveaways', '0006_hikerapi_replaces_graph_api'),
    ]

    operations = [
        migrations.RenameModel(old_name='HikerSettings', new_name='ProviderSettings'),
        migrations.AlterModelOptions(name='providersettings', options={'verbose_name_plural': 'Provider settings'}),
        migrations.RenameField(model_name='providersettings', old_name='access_key', new_name='hikerapi_key'),
        migrations.AddField(
            model_name='providersettings',
            name='provider',
            field=models.CharField(
                choices=[('socialfetch', 'Social Fetch'), ('hikerapi', 'HikerAPI')], default='socialfetch', max_length=20,
            ),
        ),
        migrations.AddField(
            model_name='providersettings',
            name='socialfetch_key',
            field=models.CharField(blank=True, default='', max_length=128),
        ),
        migrations.AlterField(
            model_name='providersettings',
            name='max_comments',
            field=models.PositiveIntegerField(
                default=1000,
                help_text='Most comments fetched for one giveaway. Providers bill per request '
                          '(about 15 comments each), so this caps the cost of a single draw.',
            ),
        ),
    ]

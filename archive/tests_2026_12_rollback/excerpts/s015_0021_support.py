# Source tests/s015_0021_support.py lines 103-117 at 0edc9a9234ddcd6ec1159640661e10b09ef1082a
# supply_identity_colour_mode
r'''
def supply_identity_colour_mode(test_case):
    """Let live Identity fixtures run at 0104/0105 without recording a later migration."""
    _require_disposable_fixture_database()
    field = Identity._meta.get_field("colour_mode")
    with connection.schema_editor() as editor:
        editor.add_field(Identity, field)

    def remove_fixture_field():
        with connection.schema_editor() as editor:
            editor.remove_field(Identity, field)

    # Cleanups run in reverse order. Remove the fixture column before 0112 adds it.
    test_case.addCleanup(remove_fixture_field)


'''

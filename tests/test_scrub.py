from incident_rag.scrub import normalize_message, scrub_pii


def test_scrub_pii_removes_email_mention_home_dir_and_token():
    # Given issue text with an e-mail, a mention, a home path and a GitHub token
    text = (
        "cc @alice-dev, mail me at jane.doe@example.com\n"
        'File "/home/jane/project/app.py", line 3\n'
        "token ghp_" + "a" * 36
    )

    # When it is scrubbed
    result = scrub_pii(text)

    # Then none of the personal data is left
    assert "alice" not in result
    assert "jane" not in result
    assert "ghp_" not in result
    assert "@<user>" in result
    assert "<email>" in result
    assert "/home/<user>/project/app.py" in result


def test_scrub_pii_keeps_decorators_and_code():
    # Given a code snippet with decorators at the start of lines
    text = "@property\ndef x(self):\n    @pytest.fixture\n    def f(): ..."

    # When it is scrubbed
    # Then the code is unchanged
    assert scrub_pii(text) == text


def test_scrub_pii_hides_secret_values_but_keeps_keys():
    # Given a settings line with a password
    # When it is scrubbed
    result = scrub_pii("PASSWORD = 'hunter22'")

    # Then the key stays and the value is gone
    assert result == "PASSWORD = <secret>"


def test_normalize_message_replaces_ids_numbers_paths_and_addresses():
    # Given a message with a path, a memory address, a number and a uuid
    message = (
        "No such file '/tmp/x/data.csv' for <Obj at 0x7f3a2b> row 42 "
        "id 123e4567-e89b-12d3-a456-426614174000"
    )

    # When it is normalised
    result = normalize_message(message)

    # Then only the stable words remain
    assert result == "No such file '<path>' for <Obj at <addr>> row <num> id <id>"


def test_normalize_message_keeps_names_with_digits():
    # Given a message mentioning a dtype name with digits in it
    # When it is normalised
    # Then the name is not treated as a number
    assert normalize_message("cannot cast float64 to int32") == "cannot cast float64 to int32"


def test_scrub_pii_keeps_matrix_multiplication_and_drops_author_names():
    # Given code using the @ operator and a git log author line
    text = "y = (a + b)@c\nAuthor: Jane Roe <jane@example.com>"

    # When it is scrubbed
    result = scrub_pii(text)

    # Then the operator stays and the author name is gone
    assert result == "y = (a + b)@c\nAuthor: <user>"


def test_normalize_message_treats_dates_as_numbers_not_paths():
    # Given a message with a slash date
    # When it is normalised
    # Then the date parts become numbers
    assert normalize_message("bad date '01/01/2017'") == "bad date '<num>/<num>/<num>'"


def test_scrub_pii_finds_aws_key_glued_to_other_text():
    # Given an AWS key id right after an escaped "=" in a URL
    # When it is scrubbed
    # Then the key is replaced
    assert scrub_pii("AWSAccessKeyId\\u003DAKIA" + "B" * 16 + "&x") == (
        "AWSAccessKeyId\\u003D<token>&x"
    )

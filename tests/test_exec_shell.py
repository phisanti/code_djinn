from codedjinn.tools.exec_shell import execute_command


def test_large_output_fully_captured(capsys):
    code, output = execute_command("seq 1 20000")
    assert code == 0
    assert len(output.encode()) == 108894
    assert output.endswith("20000\n")


def test_multibyte_chars_not_split_across_chunks(capsys):
    code, output = execute_command("python3 -c \"print('é'*30000)\"")
    assert code == 0
    assert len(output) == 30001
    assert "�" not in output

from unittest.mock import Mock, patch

import pytest
from botocore.exceptions import ClientError, ConnectionClosedError

from backend.aws import s3_client


def test_live_upload_leaves_long_retries_to_maintenance(tmp_path):
    image = tmp_path / "annotated.png"
    image.write_bytes(b"annotated image")
    client = Mock()
    client.upload_file.side_effect = ConnectionClosedError(endpoint_url="https://s3.example")
    with patch.object(s3_client, "client", return_value=client) as factory:
        with pytest.raises(RuntimeError, match="S3 upload failed"):
            s3_client.upload_file(str(image), "inspections/example.png", live=True)
    factory.assert_called_once_with(True)
    client.upload_file.assert_called_once()


def test_upload_retries_a_closed_connection_with_the_same_object(tmp_path):
    image = tmp_path / "annotated.png"
    image.write_bytes(b"annotated image")
    client = Mock()
    client.upload_file.side_effect = [ConnectionClosedError(endpoint_url="https://s3.example"), None]
    with patch.object(s3_client, "client", return_value=client), patch.object(s3_client.time, "sleep") as sleep:
        assert s3_client.upload_file(str(image), "inspections/example.png").endswith("/inspections/example.png")
    assert client.upload_file.call_count == 2
    assert client.upload_file.call_args_list[0] == client.upload_file.call_args_list[1]
    sleep.assert_called_once_with(1)


def test_upload_does_not_retry_access_denied(tmp_path):
    image = tmp_path / "annotated.png"
    image.write_bytes(b"annotated image")
    client = Mock()
    client.upload_file.side_effect = ClientError({"Error": {"Code": "AccessDenied", "Message": "denied"}}, "PutObject")
    with patch.object(s3_client, "client", return_value=client), patch.object(s3_client.time, "sleep") as sleep:
        with pytest.raises(RuntimeError, match="S3 upload failed"):
            s3_client.upload_file(str(image), "inspections/example.png")
    assert client.upload_file.call_count == 1
    sleep.assert_not_called()


def test_upload_gives_up_after_bounded_connection_retries(tmp_path):
    image = tmp_path / "annotated.png"
    image.write_bytes(b"annotated image")
    client = Mock()
    client.upload_file.side_effect = ConnectionClosedError(endpoint_url="https://s3.example")
    with patch.object(s3_client, "client", return_value=client), patch.object(s3_client.time, "sleep"):
        with pytest.raises(RuntimeError, match="S3 upload failed"):
            s3_client.upload_file(str(image), "inspections/example.png")
    assert client.upload_file.call_count == 3

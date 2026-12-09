from pathlib import Path

ROOT = Path(__file__).resolve().parents[5]


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding='utf-8')


def test_provider_metrics_is_safe_explicit_usage_strategy() -> None:
    config = read('app/config/default.py')
    sync = read('app/storage/object_storage/inventory/sync.py')
    client = read('app/integrations/storage/object_storage/providers/minio/client.py')

    assert "{'disabled', 'provider_metrics', 'full_scan'}" in config
    assert 'usage_stats_mode=usage_stats_mode' in sync
    assert "resolved_usage_mode not in {'disabled', 'provider_metrics', 'full_scan'}" in client
    assert "if resolved_usage_mode == 'provider_metrics':" in client
    assert "elif usage_stats_mode == 'full_scan':" in client
    assert "usage_stats_mode or ('full_scan' if collect_usage_stats else 'disabled')" in client


def test_minio_provider_metrics_uses_one_admin_data_usage_snapshot() -> None:
    client = read('app/integrations/storage/object_storage/providers/minio/client.py')
    assert "f'/minio/admin/{api_version}/datausageinfo'" in client
    assert "params={'capacity': 'true'}" in client
    assert "payload.get('bucketsUsageInfo')" in client
    assert "'objectsCount' not in raw_usage" in client
    admin = read('app/integrations/storage/object_storage/providers/minio/admin.py')
    assert 'def _coerce_non_negative_usage_counter(value: object) -> int | None:' in admin
    assert '    _coerce_non_negative_usage_counter,' in client
    assert 'def _coerce_non_negative_usage_counter(' not in client
    assert "_coerce_non_negative_usage_counter(raw_usage.get('size'))" in client
    assert "_coerce_non_negative_usage_counter(raw_usage.get('objectsCount'))" in client
    assert "int(raw_usage.get('size'))" not in client
    assert "int(raw_usage.get('objectsCount'))" not in client
    assert "source = f'minio_admin_data_usage_{api_version}'" in client
    assert "usage_collection = 's3_list_objects_v2'" in client
    assert 'provider_usage = _minio_admin_data_usage(' in client
    assert '_collect_bucket_usage_stats(client, name)' in client


def test_provider_metrics_never_silently_falls_back_to_full_scan() -> None:
    client = read('app/integrations/storage/object_storage/providers/minio/client.py')
    provider_branch = client.split("if usage_stats_mode == 'provider_metrics':", 1)[1].split(
        "elif usage_stats_mode == 'full_scan':", 1
    )[0]
    assert '_collect_bucket_usage_stats' not in provider_branch
    assert 'list_objects_v2' not in provider_branch


def test_bucket_detail_surfaces_usage_strategy_and_source() -> None:
    presentation = read('app/storage/object_storage/inventory/presentation.py')
    detail = read('app/templates/storage/object_storage/inventory/buckets/partials/_bucket_detail_content.html')

    assert "return 'Provider Metrics'" in presentation
    assert "return 'MinIO Admin Data Usage v3'" in presentation
    assert "'usage_collection_label': _usage_collection_label(provider_metadata)" in presentation
    assert "detail.inventory_row('Usage Source', bucket.usage_collection_label)" in detail
    assert 'Prefer provider_metrics' in detail
    assert 'use full_scan only for exact object enumeration' in detail


def test_environment_examples_keep_provider_metrics_opt_in() -> None:
    development = read('.env.example')
    production = read('deploy/env/app.env.example')

    for content in (development, production):
        assert 'OBJECT_STORAGE_INVENTORY_USAGE_STATS_MODE=disabled' in content
    for marker in ('provider_metrics', 'admin:DataUsageInfo', 'full_scan'):
        assert marker in development

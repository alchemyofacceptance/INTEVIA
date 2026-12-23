"""Count in the caller's transaction. Concurrent first requests share the primary key."""

from .models import AccountLimit


def take(key, budget, now, until):
    counter, _ = AccountLimit.objects.select_for_update().get_or_create(
        pk=key, defaults={"expires_at": until}
    )
    if counter.expires_at <= now:
        counter.used = 0
        counter.expires_at = until
    if counter.used >= budget:
        return False
    counter.used += 1
    counter.save(update_fields=["used", "expires_at"])
    return True


def spent(key, budget, now):
    """Read one counter without counting. True while its budget is used up."""
    return AccountLimit.objects.filter(pk=key, expires_at__gt=now, used__gte=budget).exists()

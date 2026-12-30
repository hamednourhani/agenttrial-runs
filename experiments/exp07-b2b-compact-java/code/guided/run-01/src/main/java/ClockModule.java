import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/**
 * Business clock operations: {@code set_clock}, {@code get_clock} and {@code advance_clock}.
 *
 * {@code set_clock} never expires anything; only {@code advance_clock} sweeps due
 * reservation expiries (RESERVED POs and active fair-share allocations) in the
 * deterministic {@code (expires_at, id)} order.
 */
public final class ClockModule {

    /** One due expiry candidate: either a PO reservation or a fair-share allocation. */
    private record Candidate(String id, String expiresAt, boolean po) {
    }

    private final BusinessClock clock;
    private final PurchasingModule purchasing;
    private final FairShareModule fairShare;
    private final PoLifecycleModule poLifecycle;

    public ClockModule(BusinessClock clock, PurchasingModule purchasing, FairShareModule fairShare,
                       PoLifecycleModule poLifecycle) {
        this.clock = clock;
        this.purchasing = purchasing;
        this.fairShare = fairShare;
        this.poLifecycle = poLifecycle;
    }

    public Object setClock(Map<String, Object> body) {
        Req r = new Req(body);
        String now = IsoDate.require(r.raw("now"), "'now'");
        String current = clock.now();
        if (current != null && IsoDate.compare(now, current) < 0) {
            throw ApiException.validation("business clock cannot move backwards from " + current
                    + " to " + now);
        }
        clock.setTo(now);
        return Json.obj("now", now);
    }

    public Object getClock(Map<String, Object> body) {
        return Json.obj("now", clock.now());
    }

    public Object advanceClock(Map<String, Object> body) {
        Req r = new Req(body);
        String to = IsoDate.require(r.raw("to"), "'to'");
        String current = clock.requireSet();
        if (IsoDate.compare(to, current) < 0) {
            throw ApiException.validation("'to' must not precede the current clock date " + current
                    + ": " + to);
        }
        clock.setTo(to);

        List<Candidate> due = new ArrayList<>();
        for (Map.Entry<String, String> entry : purchasing.activeReservationExpiries().entrySet()) {
            if (IsoDate.compare(entry.getValue(), to) <= 0) {
                due.add(new Candidate(entry.getKey(), entry.getValue(), true));
            }
        }
        for (Map.Entry<String, String> entry : fairShare.activeAllocationExpiries().entrySet()) {
            if (IsoDate.compare(entry.getValue(), to) <= 0) {
                due.add(new Candidate(entry.getKey(), entry.getValue(), false));
            }
        }
        due.sort((a, b) -> {
            int byExpiry = IsoDate.compare(a.expiresAt(), b.expiresAt());
            if (byExpiry != 0) {
                return byExpiry;
            }
            int byId = a.id().compareTo(b.id());
            if (byId != 0) {
                return byId;
            }
            return Boolean.compare(b.po(), a.po());
        });

        long releasedEach = 0L;
        long refundedCredit = 0L;
        List<Object> expiredIds = new ArrayList<>();
        for (Candidate candidate : due) {
            long released;
            long refunded;
            if (candidate.po()) {
                PoLifecycleModule.Release release = poLifecycle.expire(candidate.id());
                released = release.releasedEach();
                refunded = release.refundedCredit();
            } else {
                released = fairShare.expireAllocation(candidate.id());
                refunded = 0L;
            }
            releasedEach += released;
            refundedCredit += refunded;
            expiredIds.add(candidate.id());
        }

        return Json.obj(
                "now", to,
                "expired_ids", expiredIds,
                "released_each", releasedEach,
                "refunded_credit", refundedCredit);
    }
}

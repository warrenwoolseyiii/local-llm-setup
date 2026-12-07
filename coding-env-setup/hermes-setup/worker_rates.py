"""Decode rates from successive llama.cpp /slots samples (no text/token estimates)."""


def count(value):
    return value if type(value) is int and value >= 0 else None


class Rates:
    def __init__(self):
        self.previous = {}  # slot -> (task, decoded tokens, monotonic timestamp)

    def sample(self, slots, now):
        out, seen, keep = [], set(), {}
        for slot in slots if isinstance(slots, list) else []:
            if not isinstance(slot, dict) or type(slot.get('is_processing')) is not bool:
                continue
            sid = count(slot.get('id'))
            if sid is None or sid in seen:
                continue
            seen.add(sid)
            task = count(slot.get('id_task'))
            nt = slot.get('next_token')
            if isinstance(nt, list):
                nt = nt[0] if len(nt) == 1 else None
            decoded = count(nt.get('n_decoded')) if isinstance(nt, dict) else None
            total = count(slot.get('n_prompt_tokens'))
            processed = count(slot.get('n_prompt_tokens_processed'))
            cached = count(slot.get('n_prompt_tokens_cache'))
            done = None
            if processed is not None and cached is not None and total is not None:
                done = min(processed + cached, total)

            if not slot['is_processing']:
                phase = 'idle'
            elif decoded:
                phase = 'decoding'
            elif done is not None and total and done < total:
                phase = 'prefill'
            else:
                phase = 'waiting'

            tps = None
            if phase == 'decoding' and task is not None:
                prev = self.previous.get(sid)
                if prev and prev[0] == task and now > prev[2] and decoded >= prev[1]:
                    tps = (decoded - prev[1]) / (now - prev[2])
                keep[sid] = task, decoded, now
            out.append(dict(id=sid, task=task, phase=phase, decoded=decoded, prompt_done=done,
                            prompt_total=total, tps=tps))
        self.previous = keep  # Never bridge an idle, missing, or invalid sample.
        return out

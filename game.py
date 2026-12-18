"""Pure rules for «Тайный санта»."""
import re
import secrets


class RuleError(ValueError):
    """Safe to display in a private chat."""


def require(condition, message="Эта кнопка недоступна. Откройте «Мои игры»."):
    if not condition:
        raise RuleError(message)


def parse_budget(text: str) -> str:
    """Store a normalized label. No preset price tiers."""
    value = re.sub(r"\s+", "", text.lower()).replace("₽", "")
    if value in ("любой", "любая", "безограничений", "безлимита"):
        return "Без ограничений"
    error = "Введите сумму в рублях. Например, 800, от 500, до 1500 или 500–1500."
    match = re.fullmatch(r"(от|до)?([0-9]+)(?:(?:-|–|—|до)([0-9]+))?", value)
    require(match and len(value) <= 64, error)
    prefix, first, last = match.groups()
    low = int(first)
    if last:
        require(prefix != "до", error)
        high = int(last)
        require(high >= low, "Верхняя граница меньше нижней. Попробуйте ещё раз.")
        if high != low:
            return f"от {low} до {high} ₽"
    return f"{prefix + ' ' if prefix else ''}{low} ₽"


def draw(players, exclusions):
    """A random directed cycle with symmetric forbidden adjacencies."""
    users = list(players)
    n = len(users)
    require(n >= 3, "Нужно хотя бы три участника.")
    require(n == len(set(users)), "В списке есть повторы.")
    rng = secrets.SystemRandom()
    rng.shuffle(users)
    if exclusions:
        blocked = {u: set() for u in users}
        for a, b in exclusions:
            blocked[a].add(b)
            blocked[b].add(a)
        impossible = "С этими исключениями жеребьёвка невозможна. Уберите часть ограничений."
        require(all(len(s) <= n - 3 for s in blocked.values()), impossible)
        # Uniform fast path for typical cases. Fall back to iterative backtracking
        # with a work budget rather than blocking on an NP-hard instance forever.
        for _ in range(40):
            if all(users[i - 1] not in blocked[u] for i, u in enumerate(users)):
                break
            rng.shuffle(users)
        else:
            start = max(users, key=lambda u: len(blocked[u]))
            path = [start]
            free = set(users) - {start}

            def options():
                choices = list(free - blocked[path[-1]])
                rng.shuffle(choices)
                choices.sort(key=lambda u: len(blocked[u]))
                return choices

            stack = [options()]
            work = 0
            while stack:
                if not stack[-1]:
                    stack.pop()
                    free.add(path.pop())
                    continue
                candidate = stack[-1].pop()
                if len(free) == 1 and candidate in blocked[start]:
                    continue
                free.remove(candidate)
                path.append(candidate)
                if not free:
                    break
                work += len(free)
                require(work < 2_000_000, "Слишком много сочетаний. Повторите попытку или сократите исключения.")
                stack.append(options())
            require(len(path) == n, impossible)
            users = path
    return dict(zip(users, users[1:] + users[:1]))

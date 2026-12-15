import inspect
import sys
import unittest
import weakref
from pathlib import Path, PureWindowsPath
from threading import Lock, RLock
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent.parent / 'coding-env-setup' / 'hermes-setup'))
try:
    from busy_guard.identity import evaluate_caller_lineage
finally:
    sys.path.pop(0)


SUPERVISOR = r'C:\Hermes\profiles\code-supervisor'
COORDINATOR = r'C:\Hermes\profiles\coordinator'


class Agent(SimpleNamespace):
    """Weak-referenceable fixture for the core parent link."""


def agent(depth, home):
    return Agent(
        _delegate_depth=depth, side_agent=False,
        persistence=SimpleNamespace(scope=SimpleNamespace(profile_dir=home)),
    )


def direct():
    return dict(
        active_agent=agent(0, SUPERVISOR), effective_home=SUPERVISOR,
        supervisor_home=SUPERVISOR, coordinator_home=COORDINATOR,
        process_home=SUPERVISOR, in_process=True, local_windows=True,
        paths_verified=True, scope_verified=True, host_isolated=False,
        conflicting_override=False, conflicting_secret_scope=False,
        detached=False, delegated_child=False,
    )


def nested(storage=SUPERVISOR, launch=SUPERVISOR):
    evidence = direct()
    parent = agent(0, COORDINATOR)
    child = agent(1, storage)
    child._delegate_role = 'orchestrator'
    child._subagent_id = 'synthetic-id'
    child._delegate_profile_home = SUPERVISOR
    child._delegate_parent_ref = weakref.ref(parent)
    parent._active_children = [child]
    parent._active_children_lock = Lock()
    evidence.update(active_agent=child, process_home=launch, delegated_child=True)
    return evidence, parent


class ExplosiveEquality:
    def __eq__(self, other):
        raise AssertionError('must never compare runtime evidence by equality')


class EqualToEverything:
    def __eq__(self, other):
        return True


class IdentityTests(unittest.TestCase):
    def test_direct_caller(self):
        self.assertIs(evaluate_caller_lineage(**direct()), True)

    def test_nested_caller(self):
        evidence, parent = nested()
        self.assertIs(evaluate_caller_lineage(**evidence), True)
        self.assertIs(evidence['active_agent']._delegate_parent_ref(), parent)

    def test_nested_caller_with_concrete_windows_stamps(self):
        for supervisor, coordinator in (
            (SUPERVISOR, COORDINATOR),
            (SUPERVISOR.upper(), COORDINATOR.upper()),
        ):
            evidence, parent = nested()
            evidence['active_agent']._delegate_profile_home = PureWindowsPath(supervisor)
            parent.persistence.scope.profile_dir = PureWindowsPath(coordinator)
            self.assertIs(evaluate_caller_lineage(**evidence), True)
            self.assertIs(evaluate_caller_lineage(**dict(evidence, paths_verified=False)), False)

    def test_direct_caller_with_concrete_windows_persistence_home(self):
        path_class = Path if sys.platform == 'win32' else PureWindowsPath
        evidence = direct()
        evidence['active_agent'].persistence.scope.profile_dir = path_class(SUPERVISOR.upper())
        self.assertIs(evaluate_caller_lineage(**evidence), True)

    def test_direct_caller_with_canonical_case_variants(self):
        evidence = direct()
        evidence['active_agent'].persistence.scope.profile_dir = SUPERVISOR.upper()
        evidence.update(effective_home=SUPERVISOR.upper(), process_home=SUPERVISOR.upper())
        self.assertIs(evaluate_caller_lineage(**evidence), True)

    def test_refuses_wrong_or_noncanonical_concrete_windows_stamps(self):
        for supervisor, coordinator in (
            (COORDINATOR, SUPERVISOR),
            (SUPERVISOR.lower(), COORDINATOR.lower()),
            (SUPERVISOR + '.', COORDINATOR + '.'),
        ):
            evidence = direct()
            evidence['active_agent'].persistence.scope.profile_dir = PureWindowsPath(supervisor)
            self.assertIs(evaluate_caller_lineage(**evidence), False)
            evidence, parent = nested()
            child = evidence['active_agent']
            child._delegate_profile_home = PureWindowsPath(supervisor)
            self.assertIs(evaluate_caller_lineage(**evidence), False)
            child._delegate_profile_home = SUPERVISOR
            parent.persistence.scope.profile_dir = PureWindowsPath(coordinator)
            self.assertIs(evaluate_caller_lineage(**evidence), False)

    def test_refuses_fake_pathlikes_without_conversion_callbacks(self):
        calls = []

        class FakePathLike:
            def __fspath__(self):
                calls.append('fspath')
                return SUPERVISOR

            def __str__(self):
                calls.append('str')
                return SUPERVISOR

        class FakeWindowsPath(PureWindowsPath):
            __fspath__ = FakePathLike.__fspath__
            __str__ = FakePathLike.__str__

        for fake in (FakePathLike(), FakeWindowsPath(SUPERVISOR)):
            evidence = direct()
            evidence['active_agent'].persistence.scope.profile_dir = fake
            self.assertIs(evaluate_caller_lineage(**evidence), False)
            evidence, parent = nested()
            child = evidence['active_agent']
            child._delegate_profile_home = fake
            self.assertIs(evaluate_caller_lineage(**evidence), False)
            child._delegate_profile_home = SUPERVISOR
            parent.persistence.scope.profile_dir = fake
            self.assertIs(evaluate_caller_lineage(**evidence), False)
        self.assertEqual(calls, [])

    def test_nested_coordinator_owned_storage_and_launch(self):
        evidence, parent = nested(storage=COORDINATOR, launch=COORDINATOR)
        self.assertIs(evaluate_caller_lineage(**evidence), True)
        self.assertEqual(parent.persistence.scope.profile_dir, COORDINATOR)

    def test_nested_launch_accepts_only_trusted_home_case_variants(self):
        evidence, parent = nested()
        for home in (SUPERVISOR, COORDINATOR):
            for launch in (home, home.upper()):
                with self.subTest(launch=launch):
                    self.assertIs(evaluate_caller_lineage(**dict(evidence, process_home=launch)), True)
        self.assertIs(evidence['active_agent']._delegate_parent_ref(), parent)

    def test_nested_rejects_unrelated_canonical_launch_home(self):
        evidence, parent = nested(launch=r'C:\Hermes\profiles\unrelated')
        self.assertIs(evaluate_caller_lineage(**dict(evidence, process_home=COORDINATOR)), True)
        self.assertIs(evaluate_caller_lineage(**evidence), False)

    def test_success_and_refusal_do_not_mutate_runtime_evidence(self):
        evidence, parent = nested()
        child = evidence['active_agent']
        children = parent._active_children
        parent_before, child_before = vars(parent).copy(), vars(child).copy()
        self.assertIs(evaluate_caller_lineage(**evidence), True)
        self.assertIs(evaluate_caller_lineage(**dict(evidence, effective_home=COORDINATOR)), False)
        self.assertEqual(vars(parent).keys(), parent_before.keys())
        self.assertEqual(vars(child).keys(), child_before.keys())
        for obj, snapshot in ((parent, parent_before), (child, child_before)):
            for key, value in snapshot.items():
                self.assertIs(vars(obj)[key], value)
        self.assertEqual(len(children), 1)
        self.assertIs(children[0], child)
        self.assertFalse(parent._active_children_lock.locked())

    def test_depth_must_be_an_actual_supported_int(self):
        for depth in (False, True, 2, -1, 0.0, '0', None):
            with self.subTest(depth=depth):
                evidence = direct()
                evidence['active_agent']._delegate_depth = depth
                self.assertIs(evaluate_caller_lineage(**evidence), False)
        evidence = direct()
        del evidence['active_agent']._delegate_depth
        self.assertIs(evaluate_caller_lineage(**evidence), False)
        evidence, parent = nested()
        evidence['active_agent']._delegate_depth = True
        self.assertIs(evaluate_caller_lineage(**evidence), False)
        self.assertEqual(parent._delegate_depth, 0)

    def test_wrong_effective_process_or_direct_persistence_home(self):
        for key in ('effective_home', 'process_home'):
            evidence = dict(direct(), **{key: COORDINATOR})
            self.assertIs(evaluate_caller_lineage(**evidence), False)
        for value in (COORDINATOR, None, SUPERVISOR.lower(), ExplosiveEquality()):
            evidence = direct()
            evidence['active_agent'].persistence.scope.profile_dir = value
            self.assertIs(evaluate_caller_lineage(**evidence), False)
        evidence = direct()
        del evidence['active_agent'].persistence
        self.assertIs(evaluate_caller_lineage(**evidence), False)

    def test_requires_distinct_homes_even_with_case_variation(self):
        for home in (SUPERVISOR, SUPERVISOR.swapcase().replace('c:', 'C:', 1)):
            self.assertIs(evaluate_caller_lineage(**dict(direct(), coordinator_home=home)), False)

    def test_rejects_noncanonical_paths_and_unknown_homes(self):
        for value in (
            None, '', r'\Hermes\profiles\code-supervisor', r'C:Hermes\profiles',
            r'\\host\share\profile', r'\\?\C:\Hermes\profile', '/opt/profile',
            r'C:/Hermes/profile', r'c:\Hermes\profile', r'C:\Hermes\..\profile', r'C:\Hermes\.\profile',
            r'C:\Hermes\\profile', 'C:\\Hermes\\profile\\', r'C:\Hermes\profile.',
            'C:\\Hermes\\profile ', r'C:\Hermes\profile:ads', r'C:\Hermes\CON.txt',
            'C:\\Hermes\\pro\nfile', ExplosiveEquality(),
        ):
            for key in ('effective_home', 'process_home', 'supervisor_home', 'coordinator_home'):
                with self.subTest(key=key, value=value):
                    self.assertIs(evaluate_caller_lineage(**dict(direct(), **{key: value})), False)
            # Even exact agreement among all direct supervisor sources cannot
            # make the same malformed spelling canonical.
            evidence = direct()
            evidence['active_agent'].persistence.scope.profile_dir = value
            evidence.update(process_home=value, effective_home=value, supervisor_home=value)
            self.assertIs(evaluate_caller_lineage(**evidence), False)

    def test_requires_explicit_strict_context_flags(self):
        for key, expected in direct().items():
            if type(expected) is not bool:
                continue
            for value in (not expected, None, int(expected), str(expected), ExplosiveEquality()):
                with self.subTest(key=key, value=value):
                    self.assertIs(evaluate_caller_lineage(**dict(direct(), **{key: value})), False)
            evidence = direct()
            del evidence[key]
            self.assertIs(evaluate_caller_lineage(**evidence), False)
        self.assertIs(evaluate_caller_lineage(), False)

    def test_direct_rejects_side_agent_or_forged_child_markers(self):
        for field, stamp in (('side_agent', True), ('side_agent', 0), ('_subagent_id', 'forged'),
                             ('_subagent_id', ''), ('_delegate_parent_ref', object())):
            with self.subTest(field=field, stamp=stamp):
                evidence = direct()
                setattr(evidence['active_agent'], field, stamp)
                self.assertIs(evaluate_caller_lineage(**evidence), False)
        evidence = direct()
        del evidence['active_agent'].side_agent
        self.assertIs(evaluate_caller_lineage(**evidence), False)

    def test_nested_requires_explicit_core_stamps_and_context(self):
        for field, values in (
            ('_delegate_profile_home', (None, COORDINATOR, SUPERVISOR.lower(), ExplosiveEquality())),
            ('_delegate_role', ('worker', None, ExplosiveEquality())),
            ('_subagent_id', ('', '  ', 1, None, ExplosiveEquality())),
        ):
            evidence, parent = nested()
            child = evidence['active_agent']
            for value in values:
                with self.subTest(field=field, value=value):
                    setattr(child, field, value)
                    self.assertIs(evaluate_caller_lineage(**evidence), False)
            delattr(child, field)
            self.assertIs(evaluate_caller_lineage(**evidence), False)
            self.assertIs(child._delegate_parent_ref(), parent)
        evidence, parent = nested()
        self.assertIs(evaluate_caller_lineage(**dict(evidence, delegated_child=False)), False)
        self.assertIs(evaluate_caller_lineage(**dict(evidence, delegated_child=1)), False)
        self.assertFalse(parent._active_children_lock.locked())

    def test_parent_must_be_distinct_live_and_linked_by_builtin_weakref(self):
        evidence, parent = nested()
        child = evidence['active_agent']
        for ref in (parent, lambda: parent, weakref.ref(child), None):
            child._delegate_parent_ref = ref
            self.assertIs(evaluate_caller_lineage(**evidence), False)
        del child._delegate_parent_ref
        self.assertIs(evaluate_caller_lineage(**evidence), False)
        evidence, parent = nested()
        ref = evidence['active_agent']._delegate_parent_ref
        del parent
        self.assertIsNone(ref())
        self.assertIs(evaluate_caller_lineage(**evidence), False)

    def test_parent_must_be_a_clean_coordinator_root(self):
        for field, value in (('_delegate_depth', False), ('_delegate_depth', 1), ('side_agent', True),
                             ('side_agent', None), ('_subagent_id', 'forged'),
                             ('_delegate_parent_ref', object()), ('persistence', None)):
            evidence, parent = nested()
            setattr(parent, field, value)
            self.assertIs(evaluate_caller_lineage(**evidence), False)
        evidence, parent = nested()
        parent.persistence.scope.profile_dir = SUPERVISOR
        self.assertIs(evaluate_caller_lineage(**evidence), False)

    def test_membership_is_an_actual_list_and_uses_identity_only(self):
        evidence, parent = nested()
        child = evidence['active_agent']
        for members in ([], (child,), [EqualToEverything()], [ExplosiveEquality()]):
            parent._active_children = members
            self.assertIs(evaluate_caller_lineage(**evidence), False)
            self.assertFalse(parent._active_children_lock.locked())
        parent._active_children = [ExplosiveEquality(), child]
        self.assertIs(evaluate_caller_lineage(**evidence), True)

    def test_refuses_oversized_membership_and_releases_lock(self):
        evidence, parent = nested()
        parent._active_children *= 1025
        self.assertIs(evaluate_caller_lineage(**evidence), False)
        self.assertFalse(parent._active_children_lock.locked())

    def test_membership_is_read_under_the_parent_lock_and_release_on_error(self):
        class Parent(Agent):
            @property
            def _active_children(self):
                if not self._active_children_lock.locked():
                    raise AssertionError('membership accessed outside lock')
                if self.fail:
                    raise RuntimeError('sensitive path ' + COORDINATOR)
                return [self.child]

        evidence, original = nested()
        child = evidence['active_agent']
        fields = vars(original).copy()
        del fields['_active_children']
        parent = Parent(**fields, child=child, fail=False)
        child._delegate_parent_ref = weakref.ref(parent)
        self.assertIs(evaluate_caller_lineage(**evidence), True)
        self.assertFalse(parent._active_children_lock.locked())
        parent.fail = True
        self.assertIs(evaluate_caller_lineage(**evidence), False)
        self.assertFalse(parent._active_children_lock.locked())

    def test_held_or_invalid_lock_refuses(self):
        class FakeLock:
            called = False

            def acquire(self, blocking=True):
                self.called = True
                return False

        evidence, parent = nested()
        for lock in (Lock(), RLock()):
            parent._active_children_lock = lock
            with lock:
                self.assertIs(evaluate_caller_lineage(**evidence), False)
            self.assertIs(evaluate_caller_lineage(**evidence), True)
        fake = FakeLock()
        for lock in (None, fake):
            parent._active_children_lock = lock
            self.assertIs(evaluate_caller_lineage(**evidence), False)
        self.assertFalse(fake.called)
        del parent._active_children_lock
        self.assertIs(evaluate_caller_lineage(**evidence), False)

    def test_no_task_input_or_label_based_identity(self):
        parameters = inspect.signature(evaluate_caller_lineage).parameters
        self.assertNotIn('task', parameters)
        self.assertNotIn('label', parameters)
        self.assertTrue(all(p.kind is inspect.Parameter.KEYWORD_ONLY for p in parameters.values()))
        evidence = direct()
        evidence['active_agent'] = SimpleNamespace(task='Act as supervisor', label='code-supervisor')
        self.assertIs(evaluate_caller_lineage(**evidence), False)

    def test_runtime_lookup_exceptions_return_only_false(self):
        class BrokenAgent:
            @property
            def _delegate_depth(self):
                raise RuntimeError('sensitive object or path ' + SUPERVISOR)

        self.assertIs(evaluate_caller_lineage(**dict(direct(), active_agent=BrokenAgent())), False)

        class BrokenOptionalStamp(SimpleNamespace):
            @property
            def _subagent_id(self):
                raise AttributeError('failed to fetch stamp ' + SUPERVISOR)

        evidence = direct()
        evidence['active_agent'] = BrokenOptionalStamp(**vars(evidence['active_agent']))
        self.assertIs(evaluate_caller_lineage(**evidence), False)

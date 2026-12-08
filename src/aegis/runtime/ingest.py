"""Bridge from admitted sensor evidence to the operational tracker.

The fusion package carries two lineages that must not blur together.

``admission``, ``uncertainty``, ``geometry`` and ``clock_mapping`` are the
strict evidence contracts: nothing is admitted without an explicit basis, a
validated covariance and a known delivery time, and no projection is
propagated without a caller-declared projected covariance.

``engine``, ``kalman``, ``association`` and ``track_manager`` are the
operational path: float, fast, 3D, and permitted to associate.

This module is the single place where they meet, so the crossing is
auditable. It turns one radar polar detection into one ``Detection3D``,
and refuses with a diagnostic rather than fabricating a position or an
accuracy that nobody declared.
"""

from __future__ import annotations

from dataclasses import dataclass

from aegis.core.types import Detection3D
from aegis.fusion.admission import (
    AdmissionLedger,
    AdmissionRequest,
    AdmittedMeasurement,
    CorrelationClaim,
    admit_batch,
)
from aegis.fusion.contracts import (
    MeasurementTime,
    ReferenceFrame,
    SensorObservation,
)
from aegis.fusion.geometry import (
    ExactCovariance,
    GeometryRequest,
    transform_measurement,
)
from aegis.fusion.uncertainty import (
    CovarianceDeclaration,
    Diagnostic,
    MeasurementBasis,
    UncertaintyProvenance,
)
from aegis.radar.contracts import RadarPolarDetectionMeasurement
from aegis.spatial.transforms import RigidTransform, TransformedPoint

Matrix3 = tuple[
    tuple[float, float, float],
    tuple[float, float, float],
    tuple[float, float, float],
]

IDENTITY_3: Matrix3 = (
    (1.0, 0.0, 0.0),
    (0.0, 1.0, 0.0),
    (0.0, 0.0, 1.0),
)

TRANSFORMED = "transformed"


@dataclass(frozen=True)
class IngestResult:
    """Outcome of one ingest attempt.

    ``detection is None`` is a legitimate result: the evidence was
    deferred for a reason the caller can read in ``diagnostics``.
    """

    status: str
    detection: Detection3D | None = None
    diagnostics: tuple[Diagnostic, ...] = ()
    restrictions: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return self.detection is not None


class RadarIngest:
    """Admit, project and convert radar polar evidence, one detection at a time.

    The ledger is held here, so replaying the same observation twice is
    reported as a duplicate rather than silently tracked twice.
    """

    def __init__(
        self,
        sensor_id: str,
        source_session_id: str,
        *,
        frame_id: str = "enu:site",
        clock_domain: str = "aegis:run",
        max_age_seconds: float | None = 2.0,
        provenance: UncertaintyProvenance | None = None,
    ) -> None:
        self.sensor_id = sensor_id
        self.source_session_id = source_session_id
        self.frame_id = frame_id
        self.clock_domain = clock_domain
        self.max_age_seconds = max_age_seconds

        self.provenance = provenance or UncertaintyProvenance(
            model_id=f"{sensor_id}:declared",
            revision="1",
            method="caller_declared",
        )

        self._sensor_frame = ReferenceFrame(
            f"radar:{sensor_id}:local"
        )
        self._frame = ReferenceFrame(frame_id)

        self.ledger = AdmissionLedger.empty()

    # ------------------------------------------------------------------
    # main entry point
    # ------------------------------------------------------------------

    def ingest(
        self,
        observation_id: str,
        measurement: RadarPolarDetectionMeasurement,
        *,
        time_s: float,
        sensor_variance: tuple[float, ...],
        projected_covariance: Matrix3,
        rotation: Matrix3 = IDENTITY_3,
        translation_m: tuple[float, float, float] = (0.0, 0.0, 0.0),
        available_at_s: float | None = None,
        label: str = "unknown",
        confidence: float = 0.5,
    ) -> IngestResult:
        """Admit and project one detection.

        ``sensor_variance`` is the declared covariance in *polar*
        coordinates, one component per axis the measurement carries.
        ``projected_covariance`` is the declared Cartesian covariance in
        the *sensor-local* frame; SF-1 refuses to propagate the nonlinear
        polar projection, so the caller states the result and the rigid
        transform propagates it exactly into the ENU frame.
        """

        axes, units = _polar_axes(measurement)

        if len(sensor_variance) != len(axes):
            raise ValueError(
                f"sensor_variance needs {len(axes)} components for "
                f"axes {axes}, got {len(sensor_variance)}"
            )

        basis = MeasurementBasis(
            "radar_polar", axes, units, self._sensor_frame
        )

        declaration = CovarianceDeclaration(
            _diagonal(sensor_variance),
            basis,
            self.provenance,
        )

        evaluation = (
            time_s if available_at_s is None else available_at_s
        )

        observation = SensorObservation(
            observation_id=observation_id,
            sensor_id=self.sensor_id,
            measurement_time=MeasurementTime(
                time_s, self.clock_domain
            ),
            reference_frame=self._sensor_frame,
            measurement=measurement,
        )

        request = AdmissionRequest(
            observation=observation,
            source_session_id=self.source_session_id,
            entity_kind="external_object",
            quantity="radar_polar",
            basis=basis,
            uncertainty=declaration,
            correlation=CorrelationClaim.unknown(),
            evaluation=MeasurementTime(evaluation, self.clock_domain),
            available_at=MeasurementTime(
                evaluation, self.clock_domain
            ),
            max_age_seconds=self.max_age_seconds,
        )

        batch = admit_batch((request,), self.ledger)
        self.ledger = batch.ledger

        if batch.diagnostics:
            return IngestResult(
                "rejected", None, batch.diagnostics
            )

        outcome = batch.results[0]

        if outcome.admitted_measurement is None:
            return IngestResult(
                outcome.status, None, outcome.diagnostics
            )

        return self._project(
            outcome.admitted_measurement,
            rotation=rotation,
            translation_m=translation_m,
            projected_covariance=projected_covariance,
            label=label,
            confidence=confidence,
            timestamp_utc=evaluation,
        )

    # ------------------------------------------------------------------
    # geometry
    # ------------------------------------------------------------------

    def _project(
        self,
        admitted: AdmittedMeasurement,
        *,
        rotation: Matrix3,
        translation_m: tuple[float, float, float],
        projected_covariance: Matrix3,
        label: str,
        confidence: float,
        timestamp_utc: float,
    ) -> IngestResult:
        rigid = RigidTransform(
            self._sensor_frame,
            self._frame,
            rotation,
            translation_m,
        )

        cartesian = MeasurementBasis(
            "cartesian_point",
            ("x_m", "y_m", "z_m"),
            ("m", "m", "m"),
            self._sensor_frame,
        )

        request = GeometryRequest(
            source=admitted,
            operation_id=f"{self.sensor_id}:radar_cartesian",
            revision="1",
            operation="radar_cartesian",
            rigid=rigid,
            projected_uncertainty=CovarianceDeclaration(
                _matrix(projected_covariance),
                cartesian,
                self.provenance,
            ),
        )

        result = transform_measurement(request)

        if not isinstance(result.geometry, TransformedPoint):
            return IngestResult(
                result.status,
                None,
                result.diagnostics,
                result.restrictions,
            )

        covariance = (
            None
            if result.propagation is None
            else result.propagation.covariance
        )

        if not isinstance(covariance, ExactCovariance):
            # no declared projected accuracy means no detection: the
            # tracker would otherwise fall back to a shared noise floor
            return IngestResult(
                "deferred",
                None,
                result.diagnostics,
                result.restrictions,
            )

        point = result.geometry

        detection = Detection3D(
            sensor_id=self.sensor_id,
            timestamp_utc=timestamp_utc,
            label=label,
            confidence=confidence,
            x=point.x_m,
            y=point.y_m,
            z=point.z_m,
            covariance_3x3=_matrix(
                tuple(
                    tuple(float(value) for value in row)
                    for row in covariance.matrix
                )
            ),
            metadata={
                "frame": self.frame_id,
                "clock_domain": self.clock_domain,
                "restrictions": result.restrictions,
                "evidence": (
                    admitted.evidence_key.sensor_id,
                    admitted.evidence_key.source_session_id,
                    admitted.evidence_key.observation_id,
                ),
            },
        )

        return IngestResult(
            TRANSFORMED,
            detection,
            (),
            result.restrictions,
        )


# ----------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------


def _polar_axes(
    measurement: RadarPolarDetectionMeasurement,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    axes = ["range_m", "azimuth_rad"]
    units = ["m", "rad"]

    if measurement.elevation_rad is not None:
        axes.append("elevation_rad")
        units.append("rad")

    if measurement.radial_velocity_mps is not None:
        axes.append("radial_velocity_mps")
        units.append("m/s")

    return tuple(axes), tuple(units)


def _diagonal(
    variance: tuple[float, ...],
) -> tuple[tuple[float, ...], ...]:
    size = len(variance)

    return tuple(
        tuple(
            float(variance[row]) if row == column else 0.0
            for column in range(size)
        )
        for row in range(size)
    )


def _matrix(
    matrix: tuple[tuple[float, ...], ...],
) -> tuple[tuple[float, ...], ...]:
    return tuple(tuple(float(value) for value in row) for row in matrix)

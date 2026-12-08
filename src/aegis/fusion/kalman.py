"""3D constant-velocity Kalman filter for airborne target tracking.

State vector: [x, y, z, vx, vy, vz] in local ENU frame.
"""

import numpy as np


class KalmanFilter3D:
    """Linear Kalman filter with a 6-D constant-velocity motion model.

    Parameters
    ----------
    dt : float
        Time step between prediction updates (seconds).
    process_noise : float
        Process noise standard deviation (m/s²).
    """

    STATE_DIM = 6  # [x, y, z, vx, vy, vz]
    MEAS_DIM = 3  # [x, y, z] position measurements

    def __init__(
        self,
        dt: float = 0.1,
        process_noise: float = 1.0,
        measurement_noise_m: float = 1.0,
    ) -> None:
        if dt <= 0:
            raise ValueError("dt must be positive")
        if process_noise < 0:
            raise ValueError("process_noise must be non-negative")
        if measurement_noise_m <= 0:
            raise ValueError("measurement_noise_m must be positive")

        self.dt = dt
        self.process_noise = process_noise
        self.measurement_noise_m = measurement_noise_m

        # state transition
        self.F = np.eye(self.STATE_DIM)
        self.F[0, 3] = dt
        self.F[1, 4] = dt
        self.F[2, 5] = dt

        # measurement matrix (position only)
        self.H = np.zeros((self.MEAS_DIM, self.STATE_DIM))
        self.H[0, 0] = 1.0
        self.H[1, 1] = 1.0
        self.H[2, 2] = 1.0

        # process noise
        self.Q = np.zeros((self.STATE_DIM, self.STATE_DIM))
        self._rebuild_q(dt)

        # initial state
        self.x = np.zeros(self.STATE_DIM)
        self.P = np.eye(self.STATE_DIM) * 100.0

        # measurement noise
        #
        # This must reflect the worst sensor feeding the track, not an
        # optimistic 1 m. A filter that believes its measurements are
        # accurate will chase noise straight into the velocity estimate.
        self.R = (
            np.eye(self.MEAS_DIM) * (measurement_noise_m ** 2)
        )
# ------------------------------------------------------------------
    # public API
    # ------------------------------------------------------------------

    def predict(self, dt: float | None = None) -> np.ndarray:
        """Advance the state by one time step (or custom *dt*).

        Returns the predicted state vector.
        """
        if dt is not None and dt != self.dt:
            self._rebuild_matrices(dt)
            self.dt = dt

        self.x = self.F @ self.x
        self.P = self.F @ self.P @ self.F.T + self.Q
        return self.x.copy()

    def update(
        self,
        measurement: np.ndarray,
        measurement_cov: np.ndarray | None = None,
    ) -> np.ndarray:
        """Incorporate a 3D position measurement.

        Parameters
        ----------
        measurement : np.ndarray
            Shape (3,) — [x, y, z] in ENU metres.
        measurement_cov : np.ndarray or None
            Shape (3, 3) — measurement noise covariance.

        Returns the updated state vector.
        """
        measurement = np.asarray(measurement, dtype=np.float64).ravel()
        if measurement.shape[0] != self.MEAS_DIM:
            raise ValueError(
                f"Expected measurement shape ({self.MEAS_DIM},), "
                f"got {measurement.shape}"
            )

        if measurement_cov is not None:
            mc = np.asarray(measurement_cov, dtype=np.float64)
            if mc.shape != (self.MEAS_DIM, self.MEAS_DIM):
                raise ValueError(
                    f"measurement_cov must be "
                    f"({self.MEAS_DIM},{self.MEAS_DIM}), "
                    f"got {mc.shape}"
                )
            self.R = mc
        else:
            self.R = (
                np.eye(self.MEAS_DIM)
                * (self.measurement_noise_m ** 2)
            )

        y = measurement - self.H @ self.x
        S = self.H @ self.P @ self.H.T + self.R
        K = self.P @ self.H.T @ np.linalg.inv(S)

        self.x = self.x + K @ y
        self.P = (np.eye(self.STATE_DIM) - K @ self.H) @ self.P

        return self.x.copy()

    @property
    def position(self) -> tuple[float, float, float]:
        return (float(self.x[0]), float(self.x[1]), float(self.x[2]))

    @property
    def velocity(self) -> tuple[float, float, float]:
        return (float(self.x[3]), float(self.x[4]), float(self.x[5]))

    @property
    def position_covariance(self) -> tuple[float, float, float]:
        return (
            float(self.P[0, 0]),
            float(self.P[1, 1]),
            float(self.P[2, 2]),
        )

    @property
    def velocity_covariance(self) -> tuple[float, float, float]:
        return (
            float(self.P[3, 3]),
            float(self.P[4, 4]),
            float(self.P[5, 5]),
        )

    def get_state(self) -> np.ndarray:
        return self.x.copy()

    def get_covariance(self) -> np.ndarray:
        return self.P.copy()

    def _rebuild_matrices(self, dt: float) -> None:
        self.F[0, 3] = dt
        self.F[1, 4] = dt
        self.F[2, 5] = dt
        self._rebuild_q(dt)

    def _rebuild_q(self, dt: float) -> None:
        q = self.process_noise * self.process_noise
        dt2 = dt * dt / 2.0
        dt3 = dt * dt * dt / 3.0
        for i in range(3):
            self.Q[i, i] = dt3 * q
            self.Q[i, i + 3] = dt2 * q
            self.Q[i + 3, i] = dt2 * q
            self.Q[i + 3, i + 3] = dt * q
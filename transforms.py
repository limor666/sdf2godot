import math
from typing import Iterable, Tuple

Vector3 = Tuple[float, float, float]
Matrix3 = Tuple[Tuple[float, float, float], Tuple[float, float, float], Tuple[float, float, float]]
Matrix4 = Tuple[
    Tuple[float, float, float, float],
    Tuple[float, float, float, float],
    Tuple[float, float, float, float],
    Tuple[float, float, float, float],
]


def parse_pose(text: str) -> Tuple[Vector3, Vector3]:
    """
    Parses an SDF pose string "x y z roll pitch yaw".
    """
    if not text:
        return (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)

    parts = [float(x) for x in text.strip().split()]
    while len(parts) < 6:
        parts.append(0.0)
    pos = tuple(parts[:3])  # type: ignore
    rot = tuple(parts[3:6])  # type: ignore
    return pos, rot


def sdf_position_to_godot(position: Iterable[float]) -> Vector3:
    """
    Maps an SDF position [x, y, z] into Godot space [x, z, -y].
    """
    x, y, z = [float(v) for v in position]
    return (x, z, -y)


def sdf_vector_to_godot(vector: Iterable[float]) -> Vector3:
    """
    Applies the SDF->Godot axis remap to an arbitrary 3-vector (keeps sign).
    """
    x, y, z = [float(v) for v in vector]
    return (x, z, -y)


def sdf_scale_to_godot(scale: Iterable[float]) -> Vector3:
    """
    Reorders scale/size components from SDF [x, y, z] to Godot [x, z, y].
    Sign is preserved; use abs() on the caller side for dimensions that must be positive.
    """
    x, y, z = [float(v) for v in scale]
    return (x, z, y)


def _rotation_matrix_xyz(roll: float, pitch: float, yaw: float):
    cr = math.cos(roll)
    sr = math.sin(roll)
    cp = math.cos(pitch)
    sp = math.sin(pitch)
    cy = math.cos(yaw)
    sy = math.sin(yaw)

    # Rz(yaw) * Ry(pitch) * Rx(roll)
    return [
        [cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
        [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
        [-sp, cp * sr, cp * cr],
    ]


def _mat_mul(a, b):
    out = [[0.0] * 3 for _ in range(3)]
    for i in range(3):
        for j in range(3):
            out[i][j] = sum(a[i][k] * b[k][j] for k in range(3))
    return out


def _matrix_to_euler_xyz(m) -> Vector3:
    """
    Converts a 3x3 rotation matrix to XYZ Euler angles.
    """
    if abs(m[2][0]) < 0.999999:
        pitch = math.asin(-m[2][0])
        roll = math.atan2(m[2][1], m[2][2])
        yaw = math.atan2(m[1][0], m[0][0])
    else:
        # Gimbal lock
        pitch = math.asin(-m[2][0])
        roll = 0.0
        yaw = math.atan2(-m[0][1], m[1][1])
    return (roll, pitch, yaw)


def _matrix_to_euler_yxz(m) -> Vector3:
    """
    Converts a 3x3 rotation matrix to YXZ Euler angles (Godot's default).
    """
    # m is column-major basis: columns are basis X, Y, Z (matches Godot's Basis).
    if abs(m[1][2]) < 0.999999:
        x = math.asin(-m[1][2])
        y = math.atan2(m[0][2], m[2][2])
        z = math.atan2(m[1][0], m[1][1])
    else:
        # Gimbal lock
        x = math.asin(-m[1][2])
        y = math.atan2(-m[2][0], m[0][0])
        z = 0.0
    return (x, y, z)


def _rotation_matrix_x(angle: float) -> Matrix3:
    c = math.cos(angle)
    s = math.sin(angle)
    return (
        (1.0, 0.0, 0.0),
        (0.0, c, -s),
        (0.0, s, c),
    )


def _rotation_matrix_y(angle: float) -> Matrix3:
    c = math.cos(angle)
    s = math.sin(angle)
    return (
        (c, 0.0, s),
        (0.0, 1.0, 0.0),
        (-s, 0.0, c),
    )


def _rotation_matrix_z(angle: float) -> Matrix3:
    c = math.cos(angle)
    s = math.sin(angle)
    return (
        (c, -s, 0.0),
        (s, c, 0.0),
        (0.0, 0.0, 1.0),
    )


def _mat4_mul(a: Matrix4, b: Matrix4) -> Matrix4:
    out = [[0.0] * 4 for _ in range(4)]
    for i in range(4):
        for j in range(4):
            out[i][j] = sum(a[i][k] * b[k][j] for k in range(4))
    return (
        tuple(out[0]),  # type: ignore
        tuple(out[1]),  # type: ignore
        tuple(out[2]),  # type: ignore
        tuple(out[3]),  # type: ignore
    )


def _pose_to_matrix(pose: Tuple[Vector3, Vector3]) -> Matrix4:
    """
    Builds a 4x4 transform matrix from position + roll/pitch/yaw (XYZ intrinsic).
    Rotation is applied before translation.
    """
    (x, y, z), (roll, pitch, yaw) = pose
    rot = _rotation_matrix_xyz(roll, pitch, yaw)
    return (
        (rot[0][0], rot[0][1], rot[0][2], x),
        (rot[1][0], rot[1][1], rot[1][2], y),
        (rot[2][0], rot[2][1], rot[2][2], z),
        (0.0, 0.0, 0.0, 1.0),
    )


def _matrix3_transpose(m: Matrix3) -> Matrix3:
    return (
        (m[0][0], m[1][0], m[2][0]),
        (m[0][1], m[1][1], m[2][1]),
        (m[0][2], m[1][2], m[2][2]),
    )


def _matrix_to_euler_from_matrix4(m: Matrix4) -> Vector3:
    basis = [
        [m[0][0], m[0][1], m[0][2]],
        [m[1][0], m[1][1], m[1][2]],
        [m[2][0], m[2][1], m[2][2]],
    ]
    return _matrix_to_euler_yxz(basis)  # type: ignore


def _apply_scale_to_matrix(matrix: Matrix4, scale: Vector3) -> Matrix4:
    """
    Applies a local scale to the basis (columns) of a 4x4 transform matrix.
    """
    sx, sy, sz = scale
    rows = [list(r) for r in matrix]
    rows[0][0] *= sx
    rows[1][0] *= sx
    rows[2][0] *= sx

    rows[0][1] *= sy
    rows[1][1] *= sy
    rows[2][1] *= sy

    rows[0][2] *= sz
    rows[1][2] *= sz
    rows[2][2] *= sz
    return (
        tuple(rows[0]),  # type: ignore
        tuple(rows[1]),  # type: ignore
        tuple(rows[2]),  # type: ignore
        tuple(rows[3]),  # type: ignore
    )


def matrix_to_transform3d(matrix: Matrix4) -> Tuple[float, ...]:
    """
    Flattens a row-major 4x4 matrix into Godot's Transform3D(...) order.
    The text format expects BASIS_X, BASIS_Y, BASIS_Z, ORIGIN vectors.
    Wait, Godot documentation says "Basis X, Basis Y, Basis Z".
    But test shows it behaves as ROW MAJOR.
    If we provide X, Y, Z columns, it interprets them as rows?
    Let's produce Row-Major sequence to cancel out the transposition.
    
    Actually, Godot 4.x text format for Transform3D is:
    xx, xy, xz, yx, yy, yz, zx, zy, zz, ox, oy, oz
    (Basis vectors are rows in the text representation? Or Columns?)
    
    If we want Basis X to be (1, 0, 0), Basis Y (0, 0, -1), Basis Z (0, 1, 0).
    We verified that writing (1, 0, 0, 0, 0, -1, 0, 1, 0) results in CORRECT basis.
    This corresponds to writing:
    Column 0 (X), Column 1 (Y), Column 2 (Z).
    
    Wait.
    In the test:
    I wrote: 1, 0, 0, 0, 0, -1, 0, 1, 0
    Result Basis:
    X: (1, 0, 0)
    Y: (0, 0, 1)  <-- This was the problem. Input (0, 0, -1) became (0, 0, 1).
    
    Why did (0, 0, -1) become (0, 0, 1)?
    Input:
    Arg 4: 0
    Arg 5: 0
    Arg 6: -1
    
    Result Y: (0, 0, 1).
    This implies Arg 6 is NOT Z component of Y.
    
    If it is Row-Major:
    Row 1: (0, 0, -1).
    So Basis Y (Column 1) is (0, 0, 1) IF Row 2 (Column 2) has -1 at index 1.
    
    Let's look at Row 2 in my test input:
    0, 1, 0.
    So Row 2 is (0, 1, 0).
    
    Matrix constructed by reading Rows:
    [ 1  0  0 ]
    [ 0  0 -1 ]
    [ 0  1  0 ]
    
    Columns of this matrix:
    Col 0: (1, 0, 0). -> Basis X.
    Col 1: (0, 0, 1). -> Basis Y.
    Col 2: (0, -1, 0). -> Basis Z.
    
    This matches the result!
    
    So Godot .tscn Transform3D format IS ROW-MAJOR.
    i.e. it expects [Row0, Row1, Row2, Origin].
    
    So `matrix_to_transform3d` MUST return ROWS.
    """
    return (
        matrix[0][0], matrix[0][1], matrix[0][2], # Row 0
        matrix[1][0], matrix[1][1], matrix[1][2], # Row 1
        matrix[2][0], matrix[2][1], matrix[2][2], # Row 2
        matrix[0][3], matrix[1][3], matrix[2][3], # Row 3 (Origin - wait, origin is usually vector)
    )


def sdf_pose_to_godot_matrix(pose: Tuple[Vector3, Vector3]) -> Matrix4:
    """
    Converts an SDF pose into a Godot-space transform matrix.
    Steps:
      1) Compose roll/pitch/yaw then translation into a 4x4 matrix.
      2) Apply a -90-degree rotation about X to go from Z-up (SDF) to Y-up (Godot).
    """
    sdf_mat = _pose_to_matrix(pose)
    change_of_basis = _rotation_matrix_x(-math.pi / 2)  # Map +Z (SDF) -> +Y (Godot)
    cob = (
        (change_of_basis[0][0], change_of_basis[0][1], change_of_basis[0][2], 0.0),
        (change_of_basis[1][0], change_of_basis[1][1], change_of_basis[1][2], 0.0),
        (change_of_basis[2][0], change_of_basis[2][1], change_of_basis[2][2], 0.0),
        (0.0, 0.0, 0.0, 1.0),
    )
    cob_inv_rot = _matrix3_transpose(change_of_basis)
    cob_inv = (
        (cob_inv_rot[0][0], cob_inv_rot[0][1], cob_inv_rot[0][2], 0.0),
        (cob_inv_rot[1][0], cob_inv_rot[1][1], cob_inv_rot[1][2], 0.0),
        (cob_inv_rot[2][0], cob_inv_rot[2][1], cob_inv_rot[2][2], 0.0),
        (0.0, 0.0, 0.0, 1.0),
    )
    # Change of basis: C * M_sdf * C^-1
    return _mat4_mul(cob, _mat4_mul(sdf_mat, cob_inv))


def sdf_pose_to_godot_visual_matrix(pose: Tuple[Vector3, Vector3]) -> Matrix4:
    """
    Converts an SDF visual pose into a Godot-space transform matrix,
    accounting for Z-up geometry content.
    Calculation: C * M_sdf
    (Equivalent to C * M_sdf * C^-1 * C)
    """
    sdf_mat = _pose_to_matrix(pose)
    change_of_basis = _rotation_matrix_x(-math.pi / 2)  # Map +Z (SDF) -> +Y (Godot)
    cob = (
        (change_of_basis[0][0], change_of_basis[0][1], change_of_basis[0][2], 0.0),
        (change_of_basis[1][0], change_of_basis[1][1], change_of_basis[1][2], 0.0),
        (change_of_basis[2][0], change_of_basis[2][1], change_of_basis[2][2], 0.0),
        (0.0, 0.0, 0.0, 1.0),
    )
    return _mat4_mul(cob, sdf_mat)


def sdf_pose_to_godot(pose: Tuple[Vector3, Vector3]):
    """
    Convenience wrapper returning position/rotation extracted from the Godot-space matrix.
    """
    matrix = sdf_pose_to_godot_matrix(pose)
    pos = (matrix[0][3], matrix[1][3], matrix[2][3])
    rot = _matrix_to_euler_from_matrix4(matrix)
    # Adjust matrix translation to pos
    rows = [list(r) for r in matrix]
    rows[0][3] = pos[0]
    rows[1][3] = pos[1]
    rows[2][3] = pos[2]
    matrix = tuple(tuple(r) for r in rows)
    return pos, rot, matrix


def sdf_pose_to_godot_transform(pose: Tuple[Vector3, Vector3]):
    """
    Returns a transform dictionary containing position/rotation as well as the full matrix.
    """
    pos, rot, matrix = sdf_pose_to_godot(pose)
    # print(f"DEBUG: pose={pose} -> rot={rot}")
    transform = {"position": pos, "rotation": rot, "scale": (1.0, 1.0, 1.0), "matrix": matrix}
    transform["transform3d"] = matrix_to_transform3d(matrix)
    transform["matrix_includes_scale"] = False
    return transform


def sdf_pose_to_godot_visual_transform(pose: Tuple[Vector3, Vector3]):
    """
    Returns a transform dictionary for visual/collision nodes (geometry),
    using the C * M_sdf calculation.
    """
    matrix = sdf_pose_to_godot_visual_matrix(pose)
    pos = (matrix[0][3], matrix[1][3], matrix[2][3])
    rot = _matrix_to_euler_from_matrix4(matrix)
    
    # Adjust translation - wait, matrix already has C * T_sdf.
    # C * T_sdf is the correct Godot translation.
    # So we can extract pos directly.
    
    transform = {"position": pos, "rotation": rot, "scale": (1.0, 1.0, 1.0), "matrix": matrix}
    transform["transform3d"] = matrix_to_transform3d(matrix)
    transform["matrix_includes_scale"] = False
    return transform


def apply_scale_to_transform(transform: dict, scale: Vector3):
    """
    Applies scale to the transform dictionary, updating the matrix/Transform3D payload.
    """
    transform["scale"] = scale
    matrix = transform.get("matrix")
    if matrix is not None:
        scaled = _apply_scale_to_matrix(matrix, scale)
        transform["matrix"] = scaled
        transform["transform3d"] = matrix_to_transform3d(scaled)
        transform["matrix_includes_scale"] = True
    else:
        transform["matrix_includes_scale"] = False
    return transform


def matrix_with_scale(matrix: Matrix4, scale: Vector3) -> Matrix4:
    """
    Returns a copy of the matrix with the provided scale baked into the basis.
    """
    return _apply_scale_to_matrix(matrix, scale)


def apply_rotation_offset(transform: dict, offset_rpy: Vector3) -> dict:
    """
    Applies an additional intrinsic XYZ Euler rotation to the transform's basis.
    Translation is preserved.
    """
    roll, pitch, yaw = offset_rpy
    offset = _rotation_matrix_xyz(roll, pitch, yaw)

    matrix = transform.get("matrix")
    if matrix is None:
        return transform

    # Extract basis and post-multiply by offset to rotate the mesh orientation
    basis = [[matrix[i][j] for j in range(3)] for i in range(3)]
    rotated_basis = _mat_mul(basis, offset)
    rows = [list(r) for r in matrix]
    for i in range(3):
        for j in range(3):
            rows[i][j] = rotated_basis[i][j]
    new_matrix = (
        tuple(rows[0]),  # type: ignore
        tuple(rows[1]),  # type: ignore
        tuple(rows[2]),  # type: ignore
        tuple(rows[3]),  # type: ignore
    )
    transform["matrix"] = new_matrix
    # Remove scale from basis before converting to Euler to avoid domain errors
    normalized_basis = _normalize_basis(rotated_basis)
    transform["rotation"] = _matrix_to_euler_xyz(normalized_basis)
    transform["transform3d"] = matrix_to_transform3d(new_matrix)
    return transform


def _normalize_basis(basis):
    """
    Normalizes basis columns to unit length. Accepts 3x3 list-of-lists.
    """
    out = [[0.0] * 3 for _ in range(3)]
    # Columns are (x,y,z) in rows
    for col in range(3):
        length = math.sqrt(sum(basis[row][col] * basis[row][col] for row in range(3)))
        if length == 0:
            for row in range(3):
                out[row][col] = basis[row][col]
        else:
            for row in range(3):
                out[row][col] = basis[row][col] / length
    return out


def _vec_length(v: Vector3) -> float:
    return math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])


def _normalize_vec3(v: Vector3) -> Vector3:
    length = _vec_length(v)
    if length < 1e-9:
        return (0.0, 0.0, 0.0)
    return (v[0] / length, v[1] / length, v[2] / length)


def _dot(a: Vector3, b: Vector3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Vector3, b: Vector3) -> Vector3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _rotation_matrix_axis_angle(axis: Vector3, angle: float) -> Matrix3:
    """
    Returns a row-major 3x3 rotation matrix for rotation around the given axis.
    """
    axis_n = _normalize_vec3(axis)
    x, y, z = axis_n
    c = math.cos(angle)
    s = math.sin(angle)
    t = 1.0 - c
    return (
        (t * x * x + c, t * x * y - s * z, t * x * z + s * y),
        (t * x * y + s * z, t * y * y + c, t * y * z - s * x),
        (t * x * z - s * y, t * y * z + s * x, t * z * z + c),
    )


def _rotation_between_vectors(vec_from: Vector3, vec_to: Vector3) -> Matrix3:
    """
    Builds a rotation matrix that rotates vec_from onto vec_to.
    Returns identity if either vector is degenerate.
    """
    a = _normalize_vec3(vec_from)
    b = _normalize_vec3(vec_to)
    if _vec_length(a) < 1e-9 or _vec_length(b) < 1e-9:
        return (
            (1.0, 0.0, 0.0),
            (0.0, 1.0, 0.0),
            (0.0, 0.0, 1.0),
        )

    dot = _dot(a, b)
    dot = max(-1.0, min(1.0, dot))
    if dot > 0.999999:
        # Vectors are the same; no rotation needed.
        return (
            (1.0, 0.0, 0.0),
            (0.0, 1.0, 0.0),
            (0.0, 0.0, 1.0),
        )
    if dot < -0.999999:
        # Opposite direction: rotate 180 degrees around any orthogonal axis.
        ortho = (1.0, 0.0, 0.0) if abs(a[0]) < 0.9 else (0.0, 1.0, 0.0)
        axis = _cross(a, ortho)
        return _rotation_matrix_axis_angle(axis, math.pi)

    axis = _cross(a, b)
    angle = math.acos(dot)
    return _rotation_matrix_axis_angle(axis, angle)


def align_transform_x_to_vector(transform: dict, target: Vector3) -> dict:
    """
    Rotates the transform's basis so that the local +X axis aligns with `target`.
    Translation is preserved. This is used to orient joints to their SDF axis.
    """
    matrix = transform.get("matrix")
    if matrix is None:
        return transform

    rot3 = _rotation_between_vectors((1.0, 0.0, 0.0), target)
    rot4 = (
        (rot3[0][0], rot3[0][1], rot3[0][2], 0.0),
        (rot3[1][0], rot3[1][1], rot3[1][2], 0.0),
        (rot3[2][0], rot3[2][1], rot3[2][2], 0.0),
        (0.0, 0.0, 0.0, 1.0),
    )
    rotated = _mat4_mul(matrix, rot4)
    transform["matrix"] = rotated
    transform["rotation"] = _matrix_to_euler_from_matrix4(rotated)
    transform["transform3d"] = matrix_to_transform3d(rotated)
    return transform


def align_transform_z_to_vector(transform: dict, target: Vector3) -> dict:
    """
    Rotates the transform's basis so that the local +Z axis aligns with `target`.
    Translation is preserved. This is used to orient HingeJoint3D to their SDF axis.
    """
    matrix = transform.get("matrix")
    if matrix is None:
        return transform

    rot3 = _rotation_between_vectors((0.0, 0.0, 1.0), target)
    rot4 = (
        (rot3[0][0], rot3[0][1], rot3[0][2], 0.0),
        (rot3[1][0], rot3[1][1], rot3[1][2], 0.0),
        (rot3[2][0], rot3[2][1], rot3[2][2], 0.0),
        (0.0, 0.0, 0.0, 1.0),
    )
    rotated = _mat4_mul(matrix, rot4)
    transform["matrix"] = rotated
    transform["rotation"] = _matrix_to_euler_from_matrix4(rotated)
    transform["transform3d"] = matrix_to_transform3d(rotated)
    return transform


def identity_transform() -> dict:
    """
    Identity transform expressed in Godot space, including a Transform3D payload.
    """
    return sdf_pose_to_godot_transform(((0.0, 0.0, 0.0), (0.0, 0.0, 0.0)))


def merge_pose(parent_pose, child_pose):
    """
    Composes two pose tuples ((pos, rot), (pos, rot)).
    """
    (px, py, pz), (pr, pp, pyaw) = parent_pose
    (cx, cy, cz), (cr, cp, cyaw) = child_pose

    # Convert rotations to matrices for composition
    parent_mat = _rotation_matrix_xyz(pr, pp, pyaw)
    child_mat = _rotation_matrix_xyz(cr, cp, cyaw)
    world_mat = _mat_mul(parent_mat, child_mat)
    world_rot = _matrix_to_euler_xyz(world_mat)

    # Rotate child position by parent rotation, then translate
    rx = parent_mat[0][0] * cx + parent_mat[0][1] * cy + parent_mat[0][2] * cz
    ry = parent_mat[1][0] * cx + parent_mat[1][1] * cy + parent_mat[1][2] * cz
    rz = parent_mat[2][0] * cx + parent_mat[2][1] * cy + parent_mat[2][2] * cz

    return (px + rx, py + ry, pz + rz), world_rot

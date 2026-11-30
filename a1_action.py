#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""GitHub Actions 版 v3：容量报告先行 + 1C1G 优先 + 自适应调速。
账号信息全部来自仓库 Secrets，本文件不含任何私有数据。
"""
import os
import random
import sys
import time

import oci

SHAPE = "VM.Standard.A1.Flex"
TIMEOUT = (10, 30)
LADDER = [(1, 1.0), (1, 4.0)]

cfg = {
    "user": os.environ["OCI_USER"],
    "fingerprint": os.environ["OCI_FINGERPRINT"],
    "tenancy": os.environ["OCI_TENANCY"],
    "region": os.environ.get("OCI_REGION", "ap-osaka-1"),
    "key_file": "key.pem",
}
with open("key.pem", "w") as f:
    f.write(os.environ["OCI_KEY"].strip() + "\n")

SSH_PUB = os.environ["SSH_PUB"]
NAME = os.environ.get("INSTANCE_NAME", "my-vps-1")
TENANCY = cfg["tenancy"]


def log(m):
    print(time.strftime("%H:%M:%S"), m, flush=True)


def cli(c):
    return c(cfg, timeout=TIMEOUT, retry_strategy=oci.retry.NoneRetryStrategy())


identity = cli(oci.identity.IdentityClient)
compute = cli(oci.core.ComputeClient)
vcn = cli(oci.core.VirtualNetworkClient)

ads = identity.list_availability_domains(TENANCY).data
ad = ads[0].name

insts = oci.pagination.list_call_get_all_results(compute.list_instances, TENANCY).data
existing = [i for i in insts if i.display_name == NAME
            and i.lifecycle_state not in ("TERMINATED", "TERMINATING")]


def capacity(ocpus, mem):
    rep = compute.create_compute_capacity_report(
        oci.core.models.CreateComputeCapacityReportDetails(
            compartment_id=TENANCY, availability_domain=ad,
            shape_availabilities=[oci.core.models.CreateCapacityReportShapeAvailabilityDetails(
                instance_shape=SHAPE,
                instance_shape_config=oci.core.models.CapacityReportInstanceShapeConfig(
                    ocpus=ocpus, memory_in_gbs=mem))])).data
    return next((r.availability_status for r in rep.shape_availabilities
                 if r.instance_shape == SHAPE), None)


def wait_state(inst_id, want, timeout=600):
    end = time.time() + timeout
    while time.time() < end:
        if compute.get_instance(inst_id).data.lifecycle_state == want:
            return True
        time.sleep(10)
    return False


def upgrade(inst_id):
    ocpus, mem = LADDER[-1]
    st = capacity(ocpus, mem)
    log(f"升配容量: {st}")
    if st != "AVAILABLE":
        return False
    compute.instance_action(inst_id, "STOP")
    if not wait_state(inst_id, "STOPPED"):
        log("停止超时，跳过")
        return False
    try:
        compute.update_instance(inst_id, oci.core.models.UpdateInstanceDetails(
            shape_config=oci.core.models.UpdateInstanceShapeConfigDetails(
                ocpus=ocpus, memory_in_gbs=mem)))
    except oci.exceptions.ServiceError as e:
        log(f"改配置失败 {e.code}，恢复启动")
        compute.instance_action(inst_id, "START")
        return False
    compute.instance_action(inst_id, "START")
    if wait_state(inst_id, "RUNNING"):
        log(f"[OK] 已升配 {ocpus}C/{mem}G")
        return True
    return False


if existing:
    sc = existing[0].shape_config
    log(f"已有实例 {existing[0].id} {existing[0].lifecycle_state} {sc.ocpus}C/{sc.memory_in_gbs}G")
    if (sc.ocpus, sc.memory_in_gbs) == LADDER[-1]:
        sys.exit(0)
    if upgrade(existing[0].id):
        sys.exit(0)
    log("本轮升配未成，等下一轮")
    sys.exit(0)

images = compute.list_images(
    TENANCY, shape=SHAPE, operating_system="Canonical Ubuntu",
    operating_system_version="24.04", sort_by="TIMECREATED", sort_order="DESC",
    limit=20).data
img = next((i for i in images if i.display_name.startswith("Canonical-Ubuntu-24.04-")
            and "aarch64" in i.display_name and i.lifecycle_state == "AVAILABLE"), None)
if not img:
    sys.exit("[!] 无镜像")
subnets = oci.pagination.list_call_get_all_results(vcn.list_subnets, TENANCY).data
subnet = next((s for s in subnets if s.lifecycle_state == "AVAILABLE"), None)
if not subnet:
    sys.exit("[!] 无子网")

log(f"AD={ad} 镜像={img.display_name} 子网={subnet.display_name}")

delay = 10.0
deadline = time.time() + 240  # 单次运行最多约 4 分钟
attempt = 0
while time.time() < deadline:
    attempt += 1
    ocpus, mem = LADDER[0]
    try:
        st = capacity(ocpus, mem)
        log(f"[{attempt}] 1C/{mem}G 容量: {st}")
        if st == "AVAILABLE":
            details = oci.core.models.LaunchInstanceDetails(
                compartment_id=TENANCY, availability_domain=ad, display_name=NAME,
                shape=SHAPE,
                shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(
                    ocpus=ocpus, memory_in_gbs=mem),
                source_details=oci.core.models.InstanceSourceViaImageDetails(
                    image_id=img.id, boot_volume_size_in_gbs=50),
                create_vnic_details=oci.core.models.CreateVnicDetails(
                    subnet_id=subnet.id, assign_public_ip=True),
                metadata={"ssh_authorized_keys": SSH_PUB})
            inst = compute.launch_instance(
                details, opc_retry_token=os.urandom(16).hex(),
                retry_strategy=oci.retry.NoneRetryStrategy()).data
            log(f"[OK] 创建成功 {inst.id} {inst.lifecycle_state}")
            upgrade(inst.id)
            sys.exit(0)
        delay = max(5.0, delay * 0.9)
    except oci.exceptions.ServiceError as e:
        log(f"[{attempt}] {e.status} {e.code} {e.message[:60]}")
        if e.status == 429:
            delay = min(60.0, delay * 1.5 + 10)
            time.sleep(30)
            continue
        delay = max(5.0, delay * 0.9)
    except Exception as e:
        log(f"[{attempt}] 异常 {type(e).__name__}")
        delay = min(60.0, delay * 1.2)
    time.sleep(delay + random.uniform(-1, 1))

log("本轮结束，等下一轮定时")
sys.exit(0)

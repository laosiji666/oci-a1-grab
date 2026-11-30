#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""GitHub Actions 版：先查容量报告，有货才提交创建；同一次运行最多试 3 轮。
所有账号信息都来自仓库 Secrets，脚本本身不含任何私有数据。
"""
import os
import sys
import time

import oci

SHAPE = "VM.Standard.A1.Flex"
TIMEOUT = (10, 30)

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

tenancy = cfg["tenancy"]
identity = oci.identity.IdentityClient(cfg, timeout=TIMEOUT,
                                       retry_strategy=oci.retry.NoneRetryStrategy())
compute = oci.core.ComputeClient(cfg, timeout=TIMEOUT,
                                 retry_strategy=oci.retry.NoneRetryStrategy())
vcn = oci.core.VirtualNetworkClient(cfg, timeout=TIMEOUT,
                                    retry_strategy=oci.retry.NoneRetryStrategy())

# 已有同名实例则退出
insts = oci.pagination.list_call_get_all_results(
    compute.list_instances, tenancy).data
for i in insts:
    if i.display_name == NAME and i.lifecycle_state not in ("TERMINATED", "TERMINATING"):
        print(f"[ok] 已存在 {NAME} {i.lifecycle_state} id={i.id}")
        sys.exit(0)

ads = identity.list_availability_domains(tenancy).data
ad = ads[0].name

images = compute.list_images(
    tenancy, shape=SHAPE, operating_system="Canonical Ubuntu",
    operating_system_version="24.04", sort_by="TIMECREATED", sort_order="DESC",
    limit=20).data
img = next((i for i in images if i.display_name.startswith("Canonical-Ubuntu-24.04-")
            and "aarch64" in i.display_name and i.lifecycle_state == "AVAILABLE"), None)
if img is None:
    print("[!] 无可用 Ubuntu 24.04 aarch64 镜像")
    sys.exit(1)

subnets = oci.pagination.list_call_get_all_results(vcn.list_subnets, tenancy).data
subnet = next((s for s in subnets if s.lifecycle_state == "AVAILABLE"), None)
if subnet is None:
    print("[!] 无可用子网")
    sys.exit(1)

print(f"[*] AD={ad} 镜像={img.display_name} 子网={subnet.display_name}")

report_details = oci.core.models.CreateComputeCapacityReportDetails(
    compartment_id=tenancy, availability_domain=ad,
    shape_availabilities=[oci.core.models.CreateCapacityReportShapeAvailabilityDetails(
        instance_shape=SHAPE,
        instance_shape_config=oci.core.models.CapacityReportInstanceShapeConfig(
            ocpus=1, memory_in_gbs=4))])

launch_details = oci.core.models.LaunchInstanceDetails(
    compartment_id=tenancy, availability_domain=ad, display_name=NAME, shape=SHAPE,
    shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(ocpus=1, memory_in_gbs=4),
    source_details=oci.core.models.InstanceSourceViaImageDetails(
        image_id=img.id, boot_volume_size_in_gbs=50),
    create_vnic_details=oci.core.models.CreateVnicDetails(
        subnet_id=subnet.id, assign_public_ip=True),
    metadata={"ssh_authorized_keys": SSH_PUB})

for attempt in range(1, 4):
    try:
        rep = compute.create_compute_capacity_report(report_details).data
        status = next((r.availability_status for r in rep.shape_availabilities
                       if r.instance_shape == SHAPE), None)
        print(f"[{attempt}] 容量: {status}")
        if status == "AVAILABLE":
            token = os.urandom(16).hex()
            inst = compute.launch_instance(
                launch_details, opc_retry_token=token,
                retry_strategy=oci.retry.NoneRetryStrategy()).data
            print(f"[OK] 创建成功 id={inst.id} state={inst.lifecycle_state}")
            sys.exit(0)
        time.sleep(60)
    except oci.exceptions.ServiceError as e:
        print(f"[{attempt}] 失败: {e.status} {e.code} {e.message[:80]}")
        time.sleep(60)
    except Exception as e:
        print(f"[{attempt}] 异常 {type(e).__name__}: {str(e)[:80]}")
        time.sleep(60)

print("[x] 本次未创建，等下一轮定时")
sys.exit(0)

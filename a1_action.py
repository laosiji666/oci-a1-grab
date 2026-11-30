#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""GitHub Actions 版：每次运行尝试创建 1 OCPU/6GB 的 A1.Flex 免费实例。
环境变量来自仓库 Secrets：
  OCI_USER, OCI_FINGERPRINT, OCI_TENANCY, OCI_REGION, OCI_KEY(私钥PEM), SSH_PUB
"""
import os
import sys
import oci

cfg = {
    "user": os.environ["OCI_USER"],
    "fingerprint": os.environ["OCI_FINGERPRINT"],
    "tenancy": os.environ["OCI_TENANCY"],
    "region": os.environ.get("OCI_REGION", "ap-osaka-1"),
    "key_file": "key.pem",
}

with open("key.pem", "w") as f:
    f.write(os.environ["OCI_KEY"].strip() + "\n")

SSH_PUB = os.environ.get(
    "SSH_PUB",
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBM6mpPcT08pODcmRr/qB6qGghEVYqkQ6I0PHNltdZp4 oracle-a1",
)

tenancy = cfg["tenancy"]
identity = oci.identity.IdentityClient(cfg)
compute = oci.core.ComputeClient(cfg)
vcn = oci.core.VirtualNetworkClient(cfg)

ads = identity.list_availability_domains(tenancy).data
ad = ads[0].name
print(f"[*] AD: {ad}")

images = compute.list_images(tenancy, operating_system="Canonical Ubuntu",
                             shape="VM.Standard.A1.Flex").data
cands = [i for i in images if i.operating_system_version and "24.04" in i.operating_system_version
         and "aarch64" in (i.display_name or "").lower()]
img = cands[0] if cands else images[0]
print(f"[*] 镜像: {img.display_name}")

subnets = vcn.list_subnets(tenancy).data
if not subnets:
    print("[!] 没有子网")
    sys.exit(1)
subnet = subnets[0]
print(f"[*] 子网: {subnet.display_name}")

details = oci.core.models.LaunchInstanceDetails(
    compartment_id=tenancy,
    availability_domain=ad,
    display_name=os.environ.get("INSTANCE_NAME", "my-vps-1"),
    shape="VM.Standard.A1.Flex",
    shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(ocpus=1, memory_in_gbs=6),
    source_details=oci.core.models.InstanceSourceViaImageDetails(
        image_id=img.id, boot_volume_size_in_gbs=50),
    create_vnic_details=oci.core.models.CreateVnicDetails(
        subnet_id=subnet.id, assign_public_ip=True),
    metadata={"ssh_authorized_keys": SSH_PUB},
)

try:
    resp = compute.launch_instance(details)
    inst = resp.data
    print(f"[OK] 创建成功 id={inst.id} state={inst.lifecycle_state}")
    sys.exit(0)
except oci.exceptions.ServiceError as e:
    print(f"[x] 失败: {e.status} {e.code} {e.message}")
    # 容量/限流视为正常，下次定时继续；其它错误也退出 0，由下一次再试
    sys.exit(0)

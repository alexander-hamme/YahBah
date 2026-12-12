import type { Metadata } from "next";
import { ProfileWorkspace } from "@/components/profile/profile-workspace";

export const metadata: Metadata = { title: "Profile · YahBah" };

export default function ProfilePage() {
  return <ProfileWorkspace />;
}

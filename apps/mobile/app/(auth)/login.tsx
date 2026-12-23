import { api } from '../../src/api/client';
import { CredentialsForm } from '../../src/components/CredentialsForm';

export default function Login() {
  return (
    <CredentialsForm
      title="Welcome back"
      action="Sign in"
      submit={(body) => api.POST('/auth/login', { body })}
    />
  );
}
